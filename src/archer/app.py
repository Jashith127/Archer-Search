from contextlib import asynccontextmanager
from datetime import datetime, timezone
from html import escape
from importlib.resources import files
from pathlib import Path
from urllib.parse import quote, quote_plus
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import asyncio
import logging
import json
import secrets
import re
import threading
from time import perf_counter
import zlib

import httpx
from fastapi import FastAPI, Query, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from archer import __version__, brave_budget, browser_history, facts, tls, views, warm, websearch
from archer.fetcher import lead_image
from archer.imagerank import rank_images, similar_query
from archer.config import settings
from archer.query import PLACE_TYPES, classify
from archer.searxng import background_search, SearXNG, SUGGEST_LIMIT, SUGGEST_MIN, SUGGEST_MAX_LENGTH, active_limits, fallback_order, local_starting
from archer.sources import USER_AGENT, TTLCache, aimodels, credits, esports, f1, games, lyrics, products, sports, watch, weather, wiki
from archer.ai_routes import router as ai_router, service as ai_service, set_cookie as ai_cookie
from archer.ai_provider import readiness
from archer.ai_service import AIService
from archer.settings_routes import page_context as settings_context, router as settings_router
from archer.home_routes import router as home_router
from archer.config import DATA_DIR
from archer import home_settings, marks, shortcuts
from archer.embed import embeddings
from archer.history import History
from archer.history_routes import history as history_store, personalizer, router as history_router
from archer.personalize import Personal, Personalizer, site_pref

log = logging.getLogger("archer")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # One shared TLS context: building one per client costs ~0.4 s each at startup.
    searx_http = httpx.AsyncClient(base_url=settings.searxng_url, timeout=settings.suggest_timeout, verify=tls.context(),
                                   headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"})
    ext = httpx.AsyncClient(timeout=5, headers={"User-Agent": USER_AGENT}, follow_redirects=True, verify=tls.context())
    async with searx_http, ext:
        app.state.searxng = searx_http
        app.state.searx = SearXNG(searx_http, probe_local=True)
        app.state.ext = ext
        app.state.ai = AIService(settings, DATA_DIR)
        app.state.history = History()
        app.state.personal = Personalizer(app.state.history)
        try:
            app.state.history.prune(settings.history_days)
            # Vectors from a model you switched away from are recomputed if you switch back.
            app.state.history.drop_orphan_vectors(keep_models={"lexical", embeddings.configured().name})
        except Exception as exc:  # a locked or damaged file must not stop the search engine
            log.warning("history prune failed: %s", type(exc).__name__)
        if settings.personalize:
            threading.Thread(target=embeddings.warm, daemon=True).start()
        threading.Thread(target=_warm_templates, daemon=True).start()
        admin_sync = asyncio.create_task(brave_budget.keep_synced(ext))
        browser_sync = asyncio.create_task(browser_history.keep_synced(app.state.history, lambda: app.state.personal))
        if aimodels.CACHE_FILE.exists():
            # Parse the saved AI-model catalog now (about a second), not during the first search.
            app.state.warm_catalog = asyncio.create_task(aimodels.ensure(ext))
        yield
        admin_sync.cancel()
        await asyncio.gather(admin_sync, return_exceptions=True)
        browser_sync.cancel()
        await app.state.ai.close()
        app.state.history.close()


def _warm_templates() -> None:
    """Compile the pages' templates off the request path; the first search otherwise compiles ~30."""
    names = ["search.html", "search_main.html", "home.html", "history.html", "companion.html", "welcome.html"]
    # Jinja compiles included fragments separately. Warm the entire first results stream.
    names[2:2] = ["base.html", "search_box.html", "pixel_mark.html", "icons.html", "ui_icons.html",
                  "brand_icons.html", "macros.html", "search_hero.html", "search_late.html", "tidbit_skeleton.html", "ai_panel.html",
                  "ratelimit_banner.html", "related.html", "pager.html", "history_recall.html"]
    names += [name for name in templates.env.list_templates() if name.startswith("heroes/")]
    for name in names:
        try:
            templates.get_template(name)
        except Exception:  # noqa: BLE001 - a template that fails here fails visibly on its own request
            pass


app = FastAPI(title="Archer", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
app.include_router(ai_router)
app.include_router(settings_router)
app.include_router(history_router)
app.include_router(home_router)

_PKG = files("archer")
_STATIC = _PKG / "static"
_SUGGEST_MIME = "application/x-suggestions+json"
app.mount("/static", StaticFiles(directory=str(_STATIC)), name="static")
templates = Jinja2Templates(directory=str(_PKG / "templates"))

# Music frames load after a click or tab switch. The companion also embeds the Home preview.
_CSP = ("default-src 'self'; img-src * data:; media-src *; style-src 'self' 'unsafe-inline'; "
        "script-src 'self'; connect-src 'self'; "
        "frame-src https://www.youtube-nocookie.com https://open.spotify.com https://embed.music.apple.com; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/static/") and response.status_code == 200:
        # CSS and JS carry a content hash (`asset()`), so a cached copy can never go stale: the
        # browser keeps it without re-checking on every page. Fonts and icons are re-checked daily.
        versioned = "v" in request.query_params
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if versioned else "public, max-age=86400"
    if response.headers.get("content-type", "").startswith("text/html"):
        csp = _CSP
        if request.url.path == "/app":
            csp = csp.replace("frame-src ", "frame-src 'self' ")
        elif request.url.path == "/app/home-preview":
            csp = csp.replace("frame-ancestors 'none'", "frame-ancestors 'self'")
        response.headers["Content-Security-Policy"] = csp
        response.headers["Referrer-Policy"] = "no-referrer"
    return response


# ------------------------------------------------------------ template helpers

def _ago(value: str | float) -> str:
    if not value:
        return ""
    try:
        when = (datetime.fromtimestamp(value, timezone.utc) if isinstance(value, (int, float))
                else datetime.fromisoformat(value.replace("Z", "+00:00")))
    except (ValueError, OverflowError, OSError):
        return ""
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    secs = (datetime.now(timezone.utc) - when).total_seconds()
    if secs < 0:
        return when.strftime("%d %b %Y")
    for size, unit in ((86400 * 30, None), (86400, "day"), (3600, "hour"), (60, "minute")):
        if secs >= size:
            if unit is None:
                return when.strftime("%d %b %Y").lstrip("0")
            n = int(secs // size)
            return f"{n} {unit}{'s' if n != 1 else ''} ago"
    return "just now"


_SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov", "edu", "nic", "gen", "ne", "or"}


def _site_name(host: str) -> str:
    """en.wikipedia.org -> Wikipedia, bbc.co.uk -> Bbc: the registrable name, Brave-style."""
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in _SECOND_LEVEL:
        name = parts[-3]
    else:
        name = parts[-2] if len(parts) >= 2 else host
    return name[:1].upper() + name[1:]


def _hue(text: str) -> int:
    return marks.hue(text)


def _subject_dots(text: str) -> list[bool]:
    return marks.dots(text)


# Currency code -> flag country (ISO 3166). EUR uses the EU flag.
_CURRENCY_COUNTRY = {
    "USD": "us", "INR": "in", "EUR": "eu", "GBP": "gb", "JPY": "jp", "AUD": "au", "CAD": "ca", "SGD": "sg",
    "AED": "ae", "CHF": "ch", "CNY": "cn", "HKD": "hk", "NZD": "nz", "SEK": "se", "NOK": "no", "DKK": "dk",
    "KRW": "kr", "RUB": "ru", "BRL": "br", "ZAR": "za", "MXN": "mx", "THB": "th", "MYR": "my", "IDR": "id",
    "PHP": "ph", "SAR": "sa", "PKR": "pk", "BDT": "bd", "LKR": "lk", "NPR": "np", "TRY": "tr", "PLN": "pl",
}


def _currency_flag(code: str) -> str:
    return wiki.flag_url(_CURRENCY_COUNTRY.get((code or "").upper(), ""))


_asset_versions: dict[tuple[str, float], str] = {}


def _asset(name: str) -> str:
    """/static/<name>?v=<content hash>: a changed CSS/JS file gets a new URL, so browsers
    never pair new HTML with a cached old stylesheet."""
    path = Path(str(_STATIC / name))
    mtime = path.stat().st_mtime
    key = (name, mtime)
    if key not in _asset_versions:
        _asset_versions[key] = zlib.crc32(path.read_bytes()).to_bytes(4, "big").hex()
    return f"/static/{name}?v={_asset_versions[key]}"


# Brand colours for the rate-limit banner, by provider.
ENGINE_COLORS = {"searxng": "#3050ff", "duckduckgo": "#de5833", "google": "#4285f4", "brave": "#fb542b"}


def _rate_limits() -> list[dict]:
    """Providers rate-limited within the last hour, with a display name and brand colour, for
    templates/ratelimit_banner.html. Only whole providers count, and only ones that are set up: an engine
    suspended inside SearXNG (its "brave" or "google") is not the Brave or Google provider."""
    ready = {name.split(":")[0] for name in fallback_order(websearch.backend())}
    ready.update(name for name in ("google", "brave") if websearch.configured(name)[0])
    out = []
    for entry in active_limits():
        key = entry["provider"]
        if key in ready and key not in {e["key"] for e in out}:
            out.append({**entry, "key": key, "label": websearch.LABELS.get(key, key), "color": ENGINE_COLORS.get(key, "#5b5fd6")})
    return out


templates.env.globals["rate_limits"] = _rate_limits
templates.env.globals["asset"] = _asset
templates.env.globals["tmdb_enabled"] = lambda: bool(settings.tmdb_api_key)
# The layout chosen in the companion app: web and news follow results_view, images and videos media_view.
templates.env.globals["compact_view"] = lambda tab: (settings.media_view if tab in ("images", "videos")
                                                     else settings.results_view) == "compact"
templates.env.globals["suggest_min"] = SUGGEST_MIN
templates.env.globals["suggest_max_length"] = SUGGEST_MAX_LENGTH
templates.env.filters["ago"] = _ago
templates.env.filters["currency_flag"] = _currency_flag
templates.env.filters["hue"] = _hue
templates.env.filters["subject_dots"] = _subject_dots
templates.env.filters["site_name"] = _site_name
templates.env.filters["qs"] = quote_plus
# encodeURIComponent's output, so a URL built here matches the one archer.js fetches (and the preload is reused).
templates.env.filters["js_uri"] = lambda value: quote(str(value), safe="-_.!~*'()")


def _display_title(title: str) -> str:
    """A panel's heading without Wikipedia's disambiguator: "Interstellar (film)" reads "Interstellar",
    since the line under the heading already says what it is. A title that is only a parenthesis stays."""
    short = re.sub(r"\s+\([^()]*\)$", "", title or "").strip()
    return short or title


templates.env.filters["display_title"] = _display_title
# Only web links become hrefs; anything else in stored history renders as plain text.
templates.env.filters["web_url"] = lambda url: url if isinstance(url, str) and re.match(r"https?://", url, re.I) else ""
templates.env.filters["money"] = aimodels.money
templates.env.filters["fact"] = facts.shape
templates.env.filters["fact_ready"] = lambda value: not re.search(r"\bQ\d+\b", str(value or ""))


def _hour_in(tz: str = "") -> float:
    """The current hour of the day (fractional) in a time zone, or on this computer when none is given.
    Drawn by the day rails (the time and sunrise panels)."""
    try:
        now = datetime.now(ZoneInfo(tz)) if tz else datetime.now().astimezone()
    except (ZoneInfoNotFoundError, ValueError):
        return -1.0
    return now.hour + now.minute / 60


def _hours(hhmm: str) -> float:
    """"06:09" -> 6.15, for placing a time on a day rail."""
    try:
        h, m = str(hhmm)[:5].split(":")
        return int(h) + int(m) / 60
    except ValueError:
        return -1.0


templates.env.filters["hour_in"] = _hour_in
templates.env.filters["hours"] = _hours


# ------------------------------------------------------------------- pages

@app.get("/", response_class=HTMLResponse)
async def home(request: Request) -> HTMLResponse:
    # Only whether a key exists; the key itself never reaches the page.
    ai = ai_service(request)
    session = ai.session(request.cookies.get("archer_session"))
    prefs = await asyncio.to_thread(home_settings.load, ai.directory)
    if prefs.background not in ("photo", "dots"):
        prefs.wallpaper = ""
    tiles = await asyncio.to_thread(shortcuts.load, ai.directory)
    response = templates.TemplateResponse(request, "home.html", {"ai_ready": readiness(settings)[0],
                                                                 "csrf": session.csrf, "home_prefs": prefs.model_dump(),
                                                                 "home_shortcuts": shortcuts.present(tiles)})
    ai_cookie(response, session)
    return response


@app.get("/app/home-preview", response_class=HTMLResponse)
async def home_preview(request: Request) -> HTMLResponse:
    ai = ai_service(request)
    tiles = await asyncio.to_thread(shortcuts.load, ai.directory)
    return templates.TemplateResponse(request, "home.html", {
        "ai_ready": readiness(settings)[0],
        "home_prefs": home_settings.HomeSettings().model_dump(),
        "home_shortcuts": shortcuts.present(tiles),
        "home_preview": True,
    }, headers={"Cache-Control": "no-store"})


def _prefetch(request: Request) -> bool:
    """Chromium and Firefox mark speculative loads; a search nobody looked at isn't history."""
    return "prefetch" in (request.headers.get("sec-purpose", "") + request.headers.get("purpose", "")).lower()


async def _personal_view(request: Request, view: views.View) -> Personal | None:
    """Rerank this page's results and gather history for it (blocks and site preferences apply even
    with history paused, since they are settings)."""
    personal = None
    if settings.personalize and view.q.strip():
        ranker = personalizer(request)
        started = perf_counter()
        try:
            async with asyncio.timeout(0.10):
                personal = await ranker.personalize(view.q, view.results, rerank=view.tab == "all")
        except Exception as exc:  # personalization is a bonus; the plain page must still render
            log.debug("using lightweight search ranking: %s", type(exc).__name__)
            personal = ranker.fast_results(view.q, view.results, rerank=view.tab == "all")
        view.results = personal.results
        log.debug("personal ranking %.0f ms, model=%s", (perf_counter() - started) * 1000, personal.model or "lightweight")
        prefs = history_store(request).sites()
        view.discussions = [d for d in view.discussions if site_pref(d.host, prefs) != -2]
    return personal


@app.get("/search")
async def search(request: Request, q: str = Query(""), tab: str = Query("all"), p: int = Query(1, ge=1, le=20), full: bool = False,
                 about: str = "") -> Response:
    if not q.strip() and not full:
        return RedirectResponse("/", status_code=302)
    if any(tok.startswith("!") for tok in q.split()):
        # Bangs: SearXNG's own page handles !engine and !!external redirects; otherwise DuckDuckGo's bangs do.
        target = settings.results_url if settings.search_provider == "searxng" else "https://duckduckgo.com/?q={q}"
        return RedirectResponse(target.format(q=quote_plus(q)), status_code=302)
    tab = tab if tab in views.TABS else "all"
    about = about.strip()[:200]
    ai = ai_service(request)
    session = ai.session(request.cookies.get("archer_session"))
    # The page streams: its header and a placeholder go out at once, the results when they're ready
    # (search.html, then search_main.html), so the browser shows the page as soon as Enter is pressed.
    response = StreamingResponse(_search_page(request, q, tab, p, full, about, ai, session),
                                 media_type="text/html; charset=utf-8")
    ai_cookie(response, session)
    # Not no-store: Chromium keeps a no-store page out of its back/forward cache, so Back from a result
    # ran the whole search again. no-cache still never reuses it without asking; private keeps it off proxies.
    response.headers["Cache-Control"] = "private, no-cache"
    return response


async def _search_page(request: Request, q: str, tab: str, p: int, full: bool, about: str, ai: AIService, session):
    exact = None
    if tab == "all" and p == 1 and not (full or about) and settings.history and settings.personalize:
        exact = personalizer(request).exact_destination(q)
    # A return link can be opened before the provider answers. Give it a search ID now.
    early_id = history_store(request).record_search(q) if exact and not _prefetch(request) else None
    query = classify(q, settings.home_currency) if q.strip() else None
    early = None
    if query and query.kind in {"calc", "unit", "color", "timestamp"} and tab == "all" and p == 1 and not full \
            and views.shown(query.kind):
        early = views.Hero(query.kind, query.data)
    yield templates.get_template("search.html").render(
        {"request": request, "q": " ".join(q.split()) if q.strip() else q, "tab": tab, "ai_view": full, "open_ended": True,
         "starting": local_starting(), "exact_destination": exact, "early": early, "early_id": early_id,
         "capture_clicks": settings.history and p == 1 and not _prefetch(request)})
    context = await _search_context(request, q, tab, p, full, about, ai, session, query, early_id)
    context["early"] = early
    view: views.View = context["v"]
    if exact and context["personal"]:
        context["personal"].recall = [page for page in context["personal"].recall if page["url"] != exact["url"]]
    # Judged after personal ranking and blocking; a destination you keep opening takes its place.
    context["navigation"] = (views.navigation_target(view.q, view.results)
                             if tab == "all" and p == 1 and not (full or about or exact) else None)
    if view.pending:
        context["tidbit_run"] = _register_tidbit(request, context, ai, session)
    yield templates.get_template("search_main.html").render({"request": request, **context})
    _warm_lazy(request, view)
    # The navigation response ends here; a separate request reads the running tidbit.
    yield "</body>\n</html>\n"


class TidbitProgress:
    """Replayable partial results, delivered independently of the search document."""
    def __init__(self):
        self.items = []
        self.changed = asyncio.Event()

    def publish(self, data):
        self.items.append(data)
        self.changed.set()


def _register_tidbit(request, context, ai, session):
    runs = getattr(request.app.state, "tidbit_runs", None)
    if runs is None:
        runs = request.app.state.tidbit_runs = {}
    key = secrets.token_urlsafe(24)
    runs[key] = (context, ai, session)
    pending = context["v"].pending
    def finished(task):
        # Keep completed work briefly so the browser can join or restore it. Running work has no deadline.
        if not task.cancelled():
            task.exception()
        task.get_loop().call_later(120, lambda: runs.pop(key, None))
    pending.add_done_callback(finished)
    return key


@app.get("/api/tidbit/{key}")
async def api_tidbit(request: Request, key: str):
    run = getattr(request.app.state, "tidbit_runs", {}).get(key)
    if not run or request.cookies.get("archer_session") != run[2].id:
        return JSONResponse({"error": "This tidbit is no longer available."}, status_code=404)
    original, ai, session = run
    context = dict(original)
    view = original["v"]
    pending, progress = view.pending, original["tidbit_progress"]

    async def stream():
        cursor = 0
        while True:
            progress.changed.clear()
            while cursor < len(progress.items):
                partial = progress.items[cursor]
                cursor += 1
                if pending.done():  # avoid briefly mounting previews when the final panel is already ready
                    break
                html = templates.get_template("tidbit_skeleton.html").render({
                    "request": request, "v": view, "partial": partial, "tidbit_run": key})
                yield json.dumps({"event": "partial", "html": html}) + "\n"
            if pending.done():
                break
            changed = asyncio.create_task(progress.changed.wait())
            try:
                await asyncio.wait([pending, changed], return_when=asyncio.FIRST_COMPLETED)
            finally:
                if not changed.done():
                    changed.cancel()
                    await asyncio.gather(changed, return_exceptions=True)
        try:
            settled = await asyncio.shield(pending)
        except Exception as exc:
            log.warning("knowledge panel failed: %s", type(exc).__name__)
            yield json.dumps({"event": "failed"}) + "\n"
            return
        settled.remembered, settled.early_lazy = view.remembered, view.early_lazy
        _warm_lazy(request, settled)
        context["v"] = settled
        info = ai.info(session, _snapshot(ai, session, settled))
        context["ai"] = info
        context["late_tidbit"] = True  # The AI offer has its own stable place in the document.
        if context["history_id"] and settings.history and settled.hero:
            history_store(request).finish_search_card(context["history_id"], context["chosen"] or view.remembered,
                                                      _hero_history_label(settled))
        html = templates.get_template("search_late.html").render({"request": request, **context})
        yield json.dumps({"event": "complete", "html": html, "snapshot": info.get("snapshot"),
                          "eligible": info.get("eligible", False), "sources": info.get("sources", [])}) + "\n"

    return StreamingResponse(stream(), media_type="application/x-ndjson", headers={
        "Cache-Control": "no-store", "X-Accel-Buffering": "no", "X-Content-Type-Options": "nosniff"})


def _warm_lazy(request: Request, view: views.View) -> None:
    """Start what the page's lazy rows will ask for (see warm.py): strip searches, the news cards'
    pictures, cast, filmography and works. Each joins a running task or a cache when asked."""
    lazy, searx, ext, q = view.lazy or {}, request.app.state.searx, request.app.state.ext, view.q
    for kind in ("images", "news", "videos"):
        if lazy.get(kind):
            warm.start(("strip", kind, q.casefold()), (lambda kind=kind: _strip_then_pictures(searx, kind, q)))
    if works := lazy.get("works"):
        warm.start(("works", works["qid"], works["role"]), lambda: wiki.works(ext, works["qid"], works["role"]))
    if cast := lazy.get("cast"):
        media, tmdb = cast["media"], str(cast["tmdb"] or "")
        if _QID.fullmatch(cast["qid"]) and media in ("movie", "tv") and _TMDB_ID.fullmatch(tmdb):
            warm.start(("cast", cast["qid"], media, tmdb), lambda: _cast(ext, cast["qid"], media, tmdb))
    if films := lazy.get("filmography"):
        tmdb = str(films["tmdb"] or "")
        if _QID.fullmatch(films["qid"]) and _TMDB_ID.fullmatch(tmdb):
            warm.start(("films", films["qid"], tmdb), lambda: _films(ext, films["qid"], tmdb))


NEWS_SHOWN = 10  # cards in a news strip (archer.js)


async def _strip_then_pictures(searx: SearXNG, kind: str, q: str) -> None:
    resp = await searx.search(q, kind)
    if kind == "news":
        # The cards that came without a picture will ask for the article's share image.
        for r in [r for r in resp.results if not r.thumbnail and not r.img_src][:NEWS_SHOWN]:
            warm.start(("lead", r.url), lambda url=r.url: lead_image(url))


def _snapshot(ai: AIService, session, view: views.View):
    return ai.snapshot(session, view) if view.tab == "all" and view.page == 1 else None


def _hero_history_label(view: views.View) -> str:
    if not view.hero:
        return ""
    title = view.hero.data.get("title", "") if isinstance(view.hero.data, dict) else ""
    return f"{view.hero.kind}:{title}"


def _record(request: Request, view: views.View, q: str, tab: str, full: bool, chosen: str) -> int | None:
    """Save the search and any explicit meaning choice once."""
    if not (settings.history and q.strip() and view.page == 1 and not _prefetch(request)):
        return None
    store: History = history_store(request)
    history_id = store.record_search(q, tab, "ai" if full else "search", chosen, _hero_history_label(view)[:200])
    if chosen:
        store.remember_meaning(q, chosen)
    return history_id


async def _search_context(request: Request, q: str, tab: str, p: int, full: bool, about: str, ai: AIService, session, query=None, early_id=None) -> dict:
    store: History = history_store(request)
    chosen = about
    if not about and settings.personalize and tab == "all" and p == 1 and q.strip():
        # A meaning picked from "Other meanings" before is what this name means to you.
        about = store.meaning(q)
    # Ready facts publish into a separate response after the document closes.
    progress = TidbitProgress()
    view = (await views.build(request.app.state.searx, request.app.state.ext, q, tab, p, about, defer=not full, query=query, on_progress=progress.publish)
            if q.strip() else views.View("", "all", 1, classify("")))
    view.remembered = about if about and not chosen else ""
    try:
        personal = await _personal_view(request, view)
    except BaseException:
        if view.pending:
            view.pending.cancel()
        raise
    history_id = early_id or _record(request, view, q, tab, full, chosen)
    if early_id and settings.history and view.hero:
        store.finish_search_card(early_id, about, _hero_history_label(view))
    snapshot = _snapshot(ai, session, view)
    provider = view.response.provider if view.response else settings.search_provider
    return {
        "v": view, "tidbit_progress": progress, "provider_page": websearch.page_url(provider, q, views.TABS[tab]),
        "provider_label": websearch.LABELS.get(provider, provider),
        "ai": ai.info(session, snapshot),
        "ai_view": full, "chosen": chosen,
        "history_id": history_id, "personal": personal,
        # Headers are sent before the search runs, so a redirect from the provider becomes a link.
        "redirect": view.response.redirect if view.response else None,
    }


@app.get("/ai")
async def ai_page(request: Request, q: str = Query("", max_length=1000)):
    # This renders a workspace/evidence only. Starting research still requires a user POST.
    return await search(request, q, "all", 1, full=True)


@app.get("/suggest")
async def suggest(request: Request, q: str = Query("")) -> JSONResponse:
    result = await request.app.state.searx.autocomplete(q, timeout=settings.suggest_timeout)
    if settings.history and settings.personalize and len(result) >= 2 and isinstance(result[1], list) and q.strip():
        # Your own past searches that start the same way come first, as Google's history suggestions do.
        mine = history_store(request).recent(limit=3, prefix=q)
        if mine:
            # Chromium reads google:suggestrelevance by position, so scores move with their terms.
            seen = {m.casefold() for m in mine}
            extra = result[4] if len(result) > 4 and isinstance(result[4], dict) else {}
            scores = extra.get("google:suggestrelevance") or []
            rest = [(t, scores[i] if i < len(scores) else 600 - i) for i, t in enumerate(result[1])
                    if isinstance(t, str) and t.casefold() not in seen]
            top = max((score for _, score in rest), default=600)
            merged = ([(m, min(1000, top + len(mine) - i)) for i, m in enumerate(mine)] + rest)[:SUGGEST_LIMIT]
            result = [result[0], [t for t, _ in merged], [], [], {"google:suggestrelevance": [score for _, score in merged]}]
    return JSONResponse(result, media_type=_SUGGEST_MIME, headers={"Cache-Control": "no-store"})


# ------------------------------------------------- lazy modules (JSON, GET-safe)

@app.get("/api/strip/{kind}")
async def strip(request: Request, kind: str, q: str = Query(..., min_length=1, max_length=300)) -> JSONResponse:
    if kind not in ("images", "news", "videos"):
        return JSONResponse([], status_code=404)
    resp = await request.app.state.searx.search(q, kind)
    results = rank_images(q, resp.results) if kind == "images" else resp.results
    items = []
    for r in results:
        thumb = r.thumbnail or r.img_src
        if kind != "news" and not thumb:
            continue
        items.append({"title": r.title, "url": r.url, "host": r.host, "thumb": thumb,
                      "ago": _ago(r.date), "source": r.source if kind == "images" else r.host,
                      "length": r.length, **({"full": r.img_src} if kind == "images" and r.img_src else {})})
        if len(items) >= 16:
            break
    return JSONResponse(items)


@app.get("/api/similar")
async def similar(request: Request, title: str = Query("", max_length=300), q: str = Query("", max_length=300),
                  exclude: str = Query("", max_length=2000)) -> JSONResponse:
    """'More like this' for the image side panel: an image search on the picked image's own title."""
    terms = similar_query(title, q)
    if not terms.strip():
        return JSONResponse([])
    resp = await request.app.state.searx.search(terms, "images")
    items = []
    for r in rank_images(terms, resp.results):
        thumb = r.thumbnail or r.img_src
        if not thumb or exclude in (r.img_src, r.thumbnail):
            continue
        items.append({"title": r.title, "url": r.url, "host": r.host, "thumb": thumb, "full": r.img_src,
                      "source": r.source or r.host, "res": r.resolution})
        if len(items) >= 24:
            break
    return JSONResponse(items)


@app.get("/api/places")
async def api_places(request: Request, cat: str, area: str = Query("", max_length=100), near: bool = False) -> JSONResponse:
    # Only known categories reach the Overpass query; the area only goes to the geocoder.
    if cat not in PLACE_TYPES:
        return JSONResponse({"error": "Unknown place type."}, status_code=404)
    try:
        return JSONResponse(await views.places_payload(request.app.state.ext, cat, area, near))
    except (httpx.HTTPError, ValueError, KeyError, IndexError):
        return JSONResponse({"error": "OpenStreetMap's servers didn't answer in time. Try again in a minute."})


@app.get("/api/product")
async def api_product(request: Request, name: str = Query(..., min_length=1, max_length=120),
                      q: str = Query(..., min_length=1, max_length=300), brand: str = Query("", max_length=60),
                      alias: str = Query("", max_length=120), used: bool = False, stale: bool = False) -> JSONResponse:
    """More prices and reviews for a product panel: this search plus a price search and a review search,
    and for an older model a search on the home country's second-hand market."""
    market = products.secondhand(name, 1, settings.home_country, 9999)["market"] if used else ""
    results = await products.gather(request.app.state.searx, name, q, market)
    return JSONResponse(products.live_parts(name, results, brand=brand, home=settings.home_currency,
                                            aliases=(alias,) if alias else (), country=settings.home_country, old=stale))


@app.get("/api/product/photos")
async def api_product_photos(request: Request, name: str = Query(..., min_length=1, max_length=120),
                             brand: str = Query("", max_length=60), alias: str = Query("", max_length=120)) -> JSONResponse:
    """Photos for a product panel, credited to the maker's site, a store or a review site."""
    resp = await request.app.state.searx.search(name, "images")
    return JSONResponse(products.photos(rank_images(name, resp.results), name, brand, (alias,) if alias else ()))


@app.get("/api/game")
async def api_game(request: Request, appid: str = Query("", max_length=10, pattern=r"^\d*$"),
                   title: str = Query("", max_length=120)) -> JSONResponse:
    """Price, deals, reviews, players and requirements for a video game panel (Steam and CheapShark)."""
    return JSONResponse(await games.details(request.app.state.ext, appid, title.strip(), settings.home_country,
                                            settings.home_currency))


_COORD = re.compile(r"-?\d{1,3}(\.\d{1,8})?")


@app.get("/api/f1")
async def api_f1(request: Request, title: str = Query("", max_length=120)) -> JSONResponse:
    """A Formula One driver or team: standing, this season's results and career totals (Jolpica)."""
    return JSONResponse(await f1.lookup(request.app.state.ext, title.strip()))


@app.get("/api/f1/next")
async def api_f1_next(request: Request) -> JSONResponse:
    """The next round: circuit and outline, session times, sprint flag, and the season as a strip."""
    try:
        return JSONResponse(await f1.next_race(request.app.state.ext))
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return JSONResponse({})


@app.get("/api/f1/qualifying")
async def api_f1_qualifying(request: Request) -> JSONResponse:
    """The last round's qualifying grid. Nothing is drawn until the reader asks to see it."""
    try:
        return JSONResponse(await f1.qualifying(request.app.state.ext))
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return JSONResponse({})


@app.get("/api/f1/gp")
async def api_f1_gp(request: Request, title: str = Query("", max_length=120)) -> JSONResponse:
    """A Grand Prix: this season's round, its circuit's outline, and who has won there."""
    return JSONResponse(await f1.grand_prix(request.app.state.ext, title.strip()))


@app.get("/api/f1/season")
async def api_f1_season(request: Request) -> JSONResponse:
    """The championship now: driver and constructor tables, next round, last podium, the calendar."""
    return JSONResponse(await f1.season(request.app.state.ext))


@app.get("/api/f1/circuit")
async def api_f1_circuit(request: Request, title: str = Query("", max_length=120),
                         lat: str = Query("", max_length=20), lon: str = Query("", max_length=20)) -> JSONResponse:
    """A circuit: its outline, the races it has held, its winners and this season's date there."""
    if not (_COORD.fullmatch(lat) and _COORD.fullmatch(lon)):
        lat = lon = ""
    return JSONResponse(await f1.circuit(request.app.state.ext, title.strip(), lat, lon))


@app.get("/api/f1/track")
async def api_f1_track(request: Request, lat: str = Query("", max_length=20), lon: str = Query("", max_length=20),
                       id: str = Query("", max_length=60)) -> JSONResponse:
    """OpenStreetMap's outline for a circuit that isn't bundled, as SVG path data. Slow when cold."""
    if not _COORD.fullmatch(lat) or not _COORD.fullmatch(lon):
        return JSONResponse({"path": ""})
    try:
        return JSONResponse({"path": await f1.track(request.app.state.ext, lat, lon, id[:60])})
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return JSONResponse({"path": ""})


_QID = re.compile(r"Q\d{1,10}")


@app.get("/api/sport/club")
async def api_sport_club(request: Request, title: str = Query("", max_length=120), league: str = Query("", max_length=12),
                         sport: str = Query("", max_length=12), country: str = Query("", max_length=12),
                         alias: str = Query("", max_length=120)) -> JSONResponse:
    """A club's table, results, fixtures, record and squad (ESPN), found through its Wikidata league."""
    league, sport, country = (v if _QID.fullmatch(v) else "" for v in (league, sport, country))
    if not title.strip():
        return JSONResponse({})
    return JSONResponse(await sports.team(request.app.state.ext, title.strip(), league, sport, country,
                                          (alias.strip(),) if alias.strip() else ()))


@app.get("/api/sport/league")
async def api_sport_league(request: Request, qid: str = Query("", max_length=12)) -> JSONResponse:
    """A league's tables and its current round of games (ESPN)."""
    return JSONResponse(await sports.league(request.app.state.ext, qid) if _QID.fullmatch(qid) else {})


@app.get("/api/esports")
async def api_esports(request: Request, title: str = Query("", max_length=120), role: str = Query("team", pattern="^(team|player)$"),
                      game: str = Query("", max_length=16)) -> JSONResponse:
    """An esports team or player: VLR.gg for Valorant, the game's Liquipedia wiki for anything else."""
    if not title.strip():
        return JSONResponse({})
    if game == "valorant":
        return JSONResponse(await esports.valorant(request.app.state.ext, title.strip(), role))
    return JSONResponse(await esports.liquipedia(request.app.state.ext, title.strip(), role, game))


@app.get("/api/vlr/img/{name}")
async def api_vlr_img(request: Request, name: str) -> Response:
    """A VLR.gg team or event logo, player photo or map picture, fetched here because its CDN turns away a
    browser that sends no Referer (and the results page sends none)."""
    got = await esports.image(request.app.state.ext, name)
    if not got:
        return Response(status_code=404)
    body, kind = got
    headers = {"Cache-Control": "public, max-age=604800"}
    if kind == "image/svg+xml":
        headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'"  # no script in an svg
    return Response(body, media_type=kind, headers=headers)


@app.get("/api/vct/season")
async def api_vct_season(request: Request, year: int = Query(0, ge=2021, le=2040),
                         event: str = Query("", pattern="^(|champions|masters|kickoff|stage1|stage2|gc|lcq)$"),
                         region: str = Query("", pattern="^(|Americas|EMEA|Pacific|China)$")) -> JSONResponse:
    """A VCT season's events (VCT and the main Game Changers ones), grouped, with the one to open on."""
    this_year = datetime.now(timezone.utc).year
    return JSONResponse(await esports.vct_season(request.app.state.ext, year or this_year, this_year, event, region))


@app.get("/api/vct/event")
async def api_vct_event(request: Request, id: str = Query("", max_length=8, pattern=r"^\d*$")) -> JSONResponse:
    """One VCT event: champion, grand final, standings with prizes and the latest results."""
    return JSONResponse(await esports.vct_event(request.app.state.ext, id))


@app.get("/api/watch")
async def api_watch(request: Request, media: str, tmdb: str) -> JSONResponse:
    """Country-specific streaming providers (TMDB / JustWatch). Needs TMDB_API_KEY."""
    if media not in ("movie", "tv") or not re.fullmatch(r"\d{1,9}", tmdb) or not settings.tmdb_api_key:
        return JSONResponse({"error": "unavailable"}, status_code=404)
    try:
        data = await watch.tmdb_providers(request.app.state.ext, settings.tmdb_api_key, media, tmdb,
                                          settings.home_country)
    except (httpx.HTTPError, ValueError, KeyError):
        return JSONResponse({"error": "TMDB didn't respond"})
    return JSONResponse(data)


@app.get("/api/portraits")
async def api_portraits(request: Request, t: list[str] = Query([], max_length=6)) -> JSONResponse:
    """Wikipedia thumbnails for the people, places and works an AI answer's key facts name."""
    titles = [title[:120] for title in t if title.strip()]
    if not titles:
        return JSONResponse({})
    try:
        return JSONResponse(await wiki.portraits(request.app.state.ext, titles))
    except (httpx.HTTPError, ValueError, KeyError):
        return JSONResponse({})


def _cast(ext: httpx.AsyncClient, qid: str, media: str, tmdb: str):
    return credits.cast(ext, qid, media, tmdb, settings.tmdb_api_key)


def _films(ext: httpx.AsyncClient, qid: str, tmdb: str):
    return credits.filmography(ext, qid, tmdb, settings.tmdb_api_key)


@app.get("/api/works")
async def api_works(request: Request, qid: str, role: str) -> JSONResponse:
    try:
        return JSONResponse(await warm.shared(("works", qid, role), lambda: wiki.works(request.app.state.ext, qid, role)))
    except (httpx.HTTPError, ValueError, KeyError):
        return JSONResponse([])


_QID = re.compile(r"Q\d{1,12}")
_TMDB_ID = re.compile(r"\d{0,9}")


@app.get("/api/cast")
async def api_cast(request: Request, qid: str, media: str = "movie", tmdb: str = "") -> JSONResponse:
    """Full cast and key crew of a film or series, with photos (TMDB when keyed, else Wikidata + Wikipedia)."""
    if not _QID.fullmatch(qid) or media not in ("movie", "tv") or not _TMDB_ID.fullmatch(tmdb):
        return JSONResponse({"error": "bad request"}, status_code=400)
    try:
        return JSONResponse(await warm.shared(("cast", qid, media, tmdb), lambda: _cast(request.app.state.ext, qid, media, tmdb)))
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return JSONResponse({"cast": [], "crew": [], "error": "unavailable"})


@app.get("/api/filmography")
async def api_filmography(request: Request, qid: str, tmdb: str = "") -> JSONResponse:
    """An actor's films and series with posters, roles and years."""
    if not _QID.fullmatch(qid) or not _TMDB_ID.fullmatch(tmdb):
        return JSONResponse({"error": "bad request"}, status_code=400)
    try:
        return JSONResponse(await warm.shared(("films", qid, tmdb), lambda: _films(request.app.state.ext, qid, tmdb)))
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return JSONResponse({"items": [], "error": "unavailable"})


@app.get("/api/spotify")
async def api_spotify(request: Request, title: str = Query(..., min_length=1, max_length=120),
                      artist: str = Query("", max_length=120),
                      kind: str = Query("track", pattern="^(track|album)$")) -> JSONResponse:
    """The Spotify player for a song or album Wikidata has no Spotify ID for, found through a web search."""
    title = lyrics.clean_title(title)
    resp = await background_search(request.app.state.searx, f"{title} {artist} spotify".strip())
    return JSONResponse(views.spotify_from_results(resp.results, title, artist, kind) or {})


@app.get("/api/news/thumb")
async def api_news_thumb(request: Request, url: str = Query(..., min_length=8, max_length=2000)) -> JSONResponse:
    """A news card's picture when the engine sent none: the article's own share image (og:image).
    Only this page's own scripts may ask; the reader only connects to public addresses."""
    if request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
        return JSONResponse({}, status_code=403)
    return JSONResponse({"thumb": await warm.shared(("lead", url), lambda: lead_image(url))})


@app.get("/api/lyrics")
async def api_lyrics(request: Request, title: str = Query("", max_length=120),
                     artist: str = Query("", max_length=120)) -> JSONResponse:
    """Lyrics matched by song title and optional artist, loaded only for music panels."""
    try:
        return JSONResponse(await lyrics.lookup(request.app.state.ext, title, artist))
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return JSONResponse({})


_FAVICON_HOST = re.compile(r"^(?=.{1,253}$)[a-z0-9-]+(?:\.[a-z0-9-]+)+$")
_FAVICON_TYPES = ("image/x-icon", "image/vnd.microsoft.icon", "image/png", "image/jpeg", "image/gif", "image/webp")
_favicons = TTLCache(ttl=7 * 86400, size=2000)


@app.get("/api/favicon/{host}")
async def favicon(request: Request, host: str, cached: bool = False) -> Response:
    """Site icons for result badges, fetched server-side and cached, so the browser
    never contacts a third party per result. Misses return 404 and the page keeps its subject mark.
    `cached` answers from the cache only: the history page uses it so that listing the sites you
    visited never asks an icon service about them."""
    host = host.lower()
    if not _FAVICON_HOST.match(host):
        return Response(status_code=404)
    hit = _favicons.get(host)
    if hit is None and cached:
        return Response(status_code=404, headers={"Cache-Control": "no-store"})
    if hit is None:
        hit = ()
        # Google's 128 px icon first (crisp at tile size on high-DPI screens; unknown sites get a 404), then DuckDuckGo's.
        for url in (f"https://www.google.com/s2/favicons?domain={host}&sz=128", f"https://icons.duckduckgo.com/ip3/{host}.ico"):
            try:
                resp = await request.app.state.ext.get(url, timeout=4)
            except httpx.HTTPError:
                continue
            ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
            if resp.status_code == 200 and ctype in _FAVICON_TYPES and 0 < len(resp.content) < 200_000:
                hit = (resp.content, ctype)
                break
        _favicons.put(host, hit, ttl=None if hit else 3600)
    if not hit:
        return Response(status_code=404)
    # Third-party bytes on our origin: never sniff, never execute (SVG is refused above).
    return Response(hit[0], media_type=hit[1], headers={
        "Cache-Control": "public, max-age=604800", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox"})


@app.get("/api/weather")
async def api_weather(request: Request, lat: float, lon: float) -> JSONResponse:
    try:
        data = await weather.forecast(request.app.state.ext, lat, lon)
    except (httpx.HTTPError, ValueError, KeyError):
        return JSONResponse({})
    return JSONResponse({"temp": data["temp"], "label": data["label"], "icon": data["icon"],
                         "time": weather.local_time(data["timezone"])})


# ------------------------------------------------------------------- history

def _day_label(at: float) -> str:
    day = datetime.fromtimestamp(at).date()
    today = datetime.now().date()
    if day == today:
        return "Today"
    if (today - day).days == 1:
        return "Yesterday"
    if (today - day).days < 7:
        return day.strftime("%A")
    return day.strftime("%A, %d %B %Y").replace(" 0", " ")


@app.get("/history", response_class=HTMLResponse)
async def history_page(request: Request, q: str = Query("", max_length=300)):
    """All your searches by day in one scroll, each with the results you opened; searchable by meaning."""
    store: History = history_store(request)
    personal: Personalizer = personalizer(request)
    matches = await personal.match_history(q) if q.strip() else []
    if q.strip():
        # A search by meaning lists the closest first, each marked with how it matched; days would
        # scatter that order.
        by_id = {e["id"]: e for e in store.entries(ids=[m["id"] for m in matches])}
        entries = [by_id[m["id"]] | {"match": m} for m in matches if m["id"] in by_id]
    else:
        entries = store.entries(limit=-1)  # everything: SQLite reads LIMIT -1 as no limit
    days: list[tuple[str, list]] = []
    for entry in entries:
        when = datetime.fromtimestamp(entry["last_at"])
        entry["time"], entry["iso"] = when.strftime("%H:%M"), when.isoformat(timespec="minutes")
        entry["day"] = _day_label(entry["last_at"])
        label = "Closest first" if q.strip() else entry["day"]
        if not days or days[-1][0] != label:
            days.append((label, []))
        days[-1][1].append(entry)
    prefs = store.sites()
    stats = store.stats()
    if stats["since"]:
        first = datetime.fromtimestamp(stats["since"]).date()
        same_year = first.year == datetime.now().year
        stats["since_text"] = ("today" if first == datetime.now().date()
                               else f"since {first.day} {first:%B}" + ("" if same_year else f" {first.year}"))
    ai = ai_service(request)
    session = ai.session(request.cookies.get("archer_session"))
    response = templates.TemplateResponse(request, "history.html", {
        "q": q, "days": days, "matched": len(entries), "stats": stats, "csrf": session.csrf,
        "topics": [] if q.strip() else await personal.topics(),
        "top_sites": [] if q.strip() else [h | {"pref": site_pref(h["host"], prefs)} for h in store.top_hosts()],
        "prefs": sorted(prefs.items()), "enabled": settings.history, "personalize": settings.personalize,
        "model": embeddings.status(),
    })
    # Never cached, never kept by a window that opened it from another site.
    response.headers["Cache-Control"] = "no-store"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    ai_cookie(response, session)
    return response


# ------------------------------------------------------------------- setup

def _companion(request: Request, template: str):
    session, context = settings_context(request)
    response = templates.TemplateResponse(request, template, context)
    response.headers["Cache-Control"] = "no-store"
    ai_cookie(response, session)
    return response


@app.get("/app", response_class=HTMLResponse)
async def companion_page(request: Request):
    """The companion app: overview and every setting. Opens as its own window from the tray."""
    return _companion(request, "companion.html")


@app.get("/app/welcome", response_class=HTMLResponse)
async def welcome_page(request: Request):
    """First-run setup: search, AI, personal defaults, startup and browser, one step at a time."""
    return _companion(request, "welcome.html")


@app.get("/settings")
def settings_redirect() -> RedirectResponse:
    # Settings became the companion app; the browser keeps any #section across the redirect.
    return RedirectResponse("/app", status_code=307)


@app.get("/setup")
def setup() -> RedirectResponse:
    return RedirectResponse("/app#browser", status_code=307)


@app.get("/opensearch.xml")
def opensearch() -> Response:
    base = escape(settings.base_url)
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<OpenSearchDescription xmlns="http://a9.com/-/spec/opensearch/1.1/">
  <ShortName>Archer</ShortName>
  <Description>Personal AI search engine</Description>
  <InputEncoding>UTF-8</InputEncoding>
  <Url type="text/html" method="get" template="{base}/search?q={{searchTerms}}"/>
  <Url type="{_SUGGEST_MIME}" method="get" template="{base}/suggest?q={{searchTerms}}"/>
</OpenSearchDescription>
"""
    return Response(xml, media_type="application/opensearchdescription+xml")


@app.get("/health")
def health() -> dict[str, str]:
    return {"app": "archer", "version": __version__}
