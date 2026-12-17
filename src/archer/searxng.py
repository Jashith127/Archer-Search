"""Archer's search front: one cached entry point for results and suggestions.

The configured provider answers (SearXNG here; DuckDuckGo, Google and Brave in `websearch.py`).
Upstream engines rate-limit and CAPTCHA quickly, so identical requests (reloads,
back/forward, lazy modules) are served from memory instead of fanning out again. When the
provider fails or is rate-limited, the next provider that is set up answers instead (if the fallback is
on) and the page says so. Rate limits are remembered for a cooldown, so later searches go straight to a
free provider, and the results page shows them in a banner until dismissed.
"""

import asyncio
import logging
import re
import time
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx

from archer.config import settings

CACHE_TTL = 600  # seconds
EMPTY_TTL = 15
RECOVERY_BUDGET = 3.0
PRIMARY_BUDGET = 1.5
START_GRACE = 0.15
RESEARCH_BUDGET = 8.0
_attempt_end = ContextVar("search_attempt_end", default=None)
_background = ContextVar("background_search", default=False)
_research_context = ContextVar("search_research_context", default=False)
log = logging.getLogger("archer.search")
# Pictures and videos for a query barely change within the hour; web results and news stay at ten minutes.
CACHE_TTLS = {"images": 3600, "videos": 3600}
_CACHE_MAX = 256
SUGGEST_MIN = 2
SUGGEST_MAX_LENGTH = 300
SUGGEST_LIMIT = 8
SUGGEST_TTL = 60
# SearXNG waits for its slowest engine (up to each engine's own timeout, several seconds for some).
# Engines that haven't answered by then are left out and listed as unresponsive.
TIME_LIMIT = 2.5
INTERACTIVE_LIMIT = 1.25  # Leave 250 ms of the primary budget for local transport and parsing.
# Engines (as SearXNG's `name__category` preference ids) Archer turns off per request. Wikidata
# only feeds SearXNG's infobox, which Archer doesn't show (it asks Wikidata itself), and it is often
# the engine that runs into TIME_LIMIT. A !wd bang still reaches it.
DISABLED_ENGINES = "wikidata__general"


def suggestion_terms(values: object, q: str) -> list[str]:
    """Bound and deduplicate provider text without changing its ordering."""
    if not isinstance(values, list):
        return []
    out = []
    seen = {q.strip().casefold()}
    for value in values:
        if not isinstance(value, str):
            continue
        value = value.strip()
        if not value or len(value) > SUGGEST_MAX_LENGTH or value.casefold() in seen:
            continue
        seen.add(value.casefold())
        out.append(value)
        if len(out) == SUGGEST_LIMIT:
            break
    return out


def suggestion_eligible(q: str) -> bool:
    text = q.strip()
    return len(q) <= SUGGEST_MAX_LENGTH and bool(text) and (
        len(text) >= SUGGEST_MIN or text.startswith(("!", ":"))
    )


@dataclass
class Result:
    title: str
    url: str
    host: str
    crumbs: list[str]
    content: str
    engines: list[str]
    date: str = ""
    thumbnail: str = ""
    img_src: str = ""
    length: str = ""
    source: str = ""
    resolution: str = ""
    visited: float = 0.0  # when you last opened this result (history), else 0
    personal: str = ""    # why personalization moved it: "raised", "lowered", "often"


@dataclass
class SearchResponse:
    results: list[Result] = field(default_factory=list)
    answers: list[dict] = field(default_factory=list)
    infoboxes: list[dict] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)
    corrections: list[str] = field(default_factory=list)
    unresponsive: list[tuple[str, str]] = field(default_factory=list)
    redirect: str | None = None
    error: str | None = None
    provider: str = "searxng"  # which provider answered
    notice: str | None = None  # e.g. "SearXNG didn't answer, so these results are from DuckDuckGo"
    limited: list[tuple[str, str]] = field(default_factory=list)  # (engine, reason) rate-limited for this search
    retry_after: str = ""


# ------------------------------------------------------------- rate limits
# Engine suspensions inside SearXNG ("Suspended: too many requests", "CAPTCHA", "access denied") and
# provider errors (429, used-up credits or quota, DuckDuckGo's bot check) all count. Not a bare "limit":
# that also matched errors that aren't rate limits.
RATE_LIMITED = re.compile(r"too many requests|captcha|access denied|rate.?limit|\b429\b|\b202\b|bot.?check|"
                          r"credits|quota|used up", re.I)
COOLDOWN = 600       # seconds a rate-limited provider is skipped
_limits: dict[str, dict] = {}


def note_limit(engine: str, reason: str, provider: str = "", retry_after: str = "") -> None:
    """Remember a rate limit. `provider` names the whole provider to skip ("searxng", "duckduckgo")."""
    now = time.time()
    # One entry per engine family: SearXNG reports "brave.images", "google cse" and "startpage news" separately.
    engine = re.split(r"[ .]", engine.strip())[0] if not provider else engine
    key = f"{provider}|{engine}".lower()
    entry = _limits.get(key) or {"engine": engine, "provider": provider, "since": now}
    try:
        delay = int(retry_after) if retry_after.isdecimal() else parsedate_to_datetime(retry_after).timestamp() - now
    except (ValueError, TypeError, OverflowError):
        delay = COOLDOWN
    entry.update(reason=reason, seen=now, until=now + max(0, delay))
    _limits[key] = entry


def recovered(provider: str) -> None:
    """A provider answered with results again: its rate limit is over, so the banner and the
    cooldown let it go now instead of an hour after it was last seen."""
    for key in [k for k, e in _limits.items() if e["provider"] == provider]:
        _limits.pop(key)


def reset_limits() -> None:
    """Forget every rate limit Archer noted ("Try again now"): each provider is asked again next search."""
    _limits.clear()


def cooling(provider: str) -> bool:
    now = time.time()
    return any(e["provider"] == provider and e["until"] > now for e in _limits.values())


def active_limits() -> list[dict]:
    """Show only current cooldowns, including longer provider Retry-After windows."""
    now = time.time()
    for key in [k for k, e in _limits.items() if e["until"] <= now]:
        _limits.pop(key)
    return sorted(_limits.values(), key=lambda e: e["seen"], reverse=True)


def fallback_order(primary: str) -> list[str]:
    """Paid fallback requires a saved key and explicit opt-in."""
    if primary == "searxng" and settings.brave_api_key and settings.brave_monthly_usd > 0:
        if settings.brave_fallback == "last":
            return [primary, "duckduckgo", "brave"]
        if settings.brave_fallback == "second":
            return [primary, "brave", "duckduckgo"]
    return [primary, "searxng" if primary == "duckduckgo" else "duckduckgo"]


def _endpoint(path: str) -> str:
    """SearXNG's address as it is now, not as it was when the client was made: a native SearXNG that
    moved port at startup re-points settings while the app may still be creating its clients."""
    return settings.searxng_url.rstrip("/") + path


def _local_down() -> bool:
    """SearXNG is meant to run on this PC but nothing listens on its port. Windows takes about two
    seconds to refuse a connection to a closed port, which every search and suggestion would wait out
    before falling back; a bind probe answers at once."""
    parts = urlsplit(settings.searxng_url)
    if parts.hostname not in ("127.0.0.1", "localhost", "::1"):
        return False
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return False
    from archer.searxng_local import port_free
    return port_free(port)


START_WAIT = 20  # seconds a search waits for the SearXNG Archer is starting


def local_starting() -> bool:
    """Archer's own SearXNG is starting up (see searxng_local.starting)."""
    if settings.searxng_runtime != "native":
        return False
    import sys
    module = sys.modules.get("archer.searxng_local")  # only ever started through that module
    return bool(module and module.starting())


def remaining_time(default: float) -> float:
    end = _attempt_end.get()
    return default if end is None else max(0.001, min(default, end - time.monotonic()))


async def _wait_for_start(allowance: float) -> bool:
    """Wait (without blocking the server) while SearXNG starts. True if it still isn't ready.
    Sending the search straight away would hang on Granian's open port anyway; waiting here lets the
    page say why, and other providers (often rate-limited from a fresh start) aren't asked meanwhile."""
    deadline = time.monotonic() + min(START_WAIT, allowance)
    while local_starting():
        left = deadline - time.monotonic()
        if left <= 0:
            return True
        await asyncio.sleep(min(0.1, left))
    return False


def _http_url(value: str | None) -> str:
    return value if isinstance(value, str) and value.startswith(("http://", "https://")) else ""


def _to_result(raw: dict) -> Result | None:
    if not isinstance(raw, dict):
        return None
    url = _http_url(raw.get("url"))
    if not url:
        return None
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return None
    if not host or parts.username or parts.password:
        return None
    crumbs = [p for p in parts.path.split("/") if p][:3]

    def string(key):
        value = raw.get(key)
        return value.strip() if isinstance(value, str) else ""

    engines = raw.get("engines")
    engines = [name for name in engines if isinstance(name, str)] if isinstance(engines, list) else []
    return Result(
        title=string("title") or url,
        url=url,
        host=host.removeprefix("www."),
        crumbs=crumbs,
        content=string("content"),
        engines=engines or [string("engine")],
        date=string("publishedDate"),
        thumbnail=_http_url(raw.get("thumbnail_src") or raw.get("thumbnail")),
        img_src=_http_url(raw.get("img_src")),
        length=str(raw.get("length") or ""),
        source=string("source") or string("metadata"),
        resolution=string("resolution"),
    )


class Search:
    def __init__(self, client: httpx.AsyncClient, probe_local: bool = False):
        self._client = client
        self._probe_local = probe_local  # skip a local SearXNG that isn't listening (see _local_down)
        self._cache: dict[tuple, tuple[float, SearchResponse]] = {}
        self._search_pending: dict[tuple, asyncio.Task] = {}
        self._suggest_cache: dict[str, tuple[float, list]] = {}
        self._suggest_pending: dict[str, asyncio.Task] = {}

    async def search(self, q: str, category: str = "general", page: int = 1) -> SearchResponse:
        # Search preferences are part of the key, so changing them never serves stale results.
        q = " ".join(q.split())
        research = _research_context.get()
        key = (self._key(q, category, page), research, _background.get())
        if key not in self._search_pending:
            task = asyncio.create_task(self._search(q, category, page, research=research))
            self._search_pending[key] = task
            task.add_done_callback(lambda done: self._search_pending.pop(key, None))
        return deepcopy(await asyncio.shield(self._search_pending[key]))

    @staticmethod
    def _key(q, category, page):
        from archer import websearch
        # Engines ignore case and spacing, so "Dune" (the panel's news and pictures) shares "dune"'s search.
        backend = websearch.backend()
        credential = {
            "brave": (settings.brave_api_key,),
            "google:serper": (settings.serper_api_key,),
            "google:cse": (settings.google_api_key, settings.google_cx),
        }.get(backend, ())
        return (" ".join(q.split()).casefold(), category, page, settings.safesearch, settings.search_language, settings.home_country,
                backend, settings.search_fallback, settings.searxng_url, hash(credential),
                settings.brave_fallback, hash(settings.brave_api_key), settings.brave_monthly_usd)

    async def _search(self, q: str, category: str = "general", page: int = 1, *, research: bool = False) -> SearchResponse:
        from archer import websearch
        key = self._key(q, category, page)
        hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < (CACHE_TTLS.get(category, CACHE_TTL)
                                              if hit[1].results or hit[1].answers else EMPTY_TTL):
            return hit[1]

        name = websearch.backend()
        if category not in websearch.CATEGORIES.get(name, ()):
            name = "duckduckgo"  # e.g. news from a Google key that only covers web and images
        names = fallback_order(name) if settings.search_fallback else [name]
        names = [n for n in names if category in websearch.CATEGORIES.get(n, ())]
        if name != "brave" and (category != "general" or research or _background.get()):
            names = [n for n in names if n != "brave"]
        fresh = [n for n in names if not cooling(n.split(":")[0])]
        if len(fresh) != len(names):
            log.debug("search cooldown skipped %s", ", ".join(n for n in names if n not in fresh))
        names = fresh
        if not names:
            label = websearch.LABELS.get(name.split(":")[0], name)
            return SearchResponse(error=f"{label} is rate-limited right now", provider=name.split(":")[0])
        primary = websearch.LABELS.get(name.split(":")[0], name)
        # (who failed first, why): the configured provider, even when its cooldown meant it wasn't asked.
        first = (primary, "rate-limited") if names[0] != name else None
        out, limited, working_empty = SearchResponse(error="No search provider is available."), [], None
        # Preserve both original attempt windows. Only a third attempt adds latency.
        deadline = time.monotonic() + (RESEARCH_BUDGET if research else RECOVERY_BUDGET)
        if len(names) == 3:
            deadline += PRIMARY_BUDGET
        for i, current in enumerate(names):
            base, label = current.split(":")[0], websearch.LABELS.get(current.split(":")[0], current)
            fallback_left = i + 1 < len(names)
            start = time.monotonic()
            left = deadline - start
            if left <= 0:
                break
            allowance = min(left, (RESEARCH_BUDGET / 2 if research else PRIMARY_BUDGET)) if fallback_left else left
            token = _attempt_end.set(start + allowance)
            try:
                async with asyncio.timeout(allowance):
                    got = await (self._searxng(q, category, page, fallback_left) if current == "searxng"
                                 else websearch.search(self._client, current, q, category, page))
            except TimeoutError:
                got = SearchResponse(error=f"{label} took too long", provider=base)
            finally:
                _attempt_end.reset(token)
            log.debug("%s %s attempt %.0f ms, %d links, error=%s", base, category,
                      (time.monotonic() - start) * 1000, len(got.results), bool(got.error))
            engines = [(engine, why) for engine, why in got.unresponsive if RATE_LIMITED.search(why or "")]
            for engine, why in engines:
                note_limit(engine, why)
            empty = not (got.results or got.answers or got.redirect)
            if got.results:
                recovered(base)
            # SearXNG reports only failed engines. Even an empty page says nothing
            # about the availability of other queries or tabs. SearXNG handles
            # per-engine backoff, Archer handles provider errors.
            provider_limited = got.error and RATE_LIMITED.search(got.error)
            if provider_limited:
                note_limit(label, got.error, base, got.retry_after)
                engines.append((label, got.error))
            limited += [e for e in engines if e not in limited]
            if first is None:
                first = (label, "rate-limited" if provider_limited
                         else got.error or ("some engines were unavailable" if engines else "no results"))
            out = got
            if not empty:
                break
            if not (got.error or engines) and working_empty is None:
                working_empty = got
        if out.error and working_empty is not None:
            out = working_empty
        out.limited = limited
        if out.provider == "searxng" and out.unresponsive and not (
            out.results or out.answers or out.redirect or out.error
        ):
            out.error = "SearXNG returned no results. Some engines were unavailable."
        if first and out.results and out.provider != name.split(":")[0]:
            why = "is rate-limited" if first[1] == "rate-limited" else f"didn't answer ({first[1]})"
            out.notice = f"{first[0]} {why}, so these results are from {websearch.LABELS.get(out.provider, out.provider)}."
        # Keep answers and a working provider's "nothing found"; never pin a failed or rate-limited response.
        if out.results or out.answers or not (out.error or limited or out.redirect):
            if len(self._cache) >= _CACHE_MAX:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = (time.monotonic(), out)
        return out

    async def _searxng(self, q: str, category: str, page: int, fallback_left: bool) -> SearchResponse:
        if self._probe_local and local_starting():
            start = time.monotonic()
            starting = await _wait_for_start(remaining_time(START_GRACE if fallback_left else START_WAIT))
            log.debug("SearXNG readiness %.0f ms, ready=%s", (time.monotonic() - start) * 1000, not starting)
            if starting:
                return SearchResponse(error="SearXNG is still starting")
        if self._probe_local and _local_down():
            return SearchResponse(error="SearXNG isn't running")
        # Bound the slowest upstream engine, leaving time to return partial results.
        # Preserve the longer wait for research and when there is no recovery path.
        quick = category == "general" and page == 1 and fallback_left and not _research_context.get()
        limit = INTERACTIVE_LIMIT if quick else TIME_LIMIT
        params = {"q": q, "format": "json", "categories": category, "pageno": page,
                  "timeout_limit": round(max(0.05, remaining_time(limit + 0.2) - 0.2), 2),
                  "disabled_engines": ",".join(filter(None, (DISABLED_ENGINES, settings.searxng_engines_off)))}
        if settings.safesearch is not None:
            params["safesearch"] = settings.safesearch
        if settings.search_language:
            params["language"] = settings.search_language
        try:
            resp = await self._client.get(_endpoint("/search"), params=params, timeout=remaining_time(12))
        except httpx.HTTPError as exc:
            return SearchResponse(error=f"SearXNG unreachable ({type(exc).__name__})")
        if resp.is_redirect:  # external bangs (!!g) make SearXNG redirect
            return SearchResponse(redirect=resp.headers.get("location"))
        if resp.status_code != 200:
            return SearchResponse(error=f"SearXNG returned HTTP {resp.status_code}", retry_after=resp.headers.get("Retry-After", ""))
        try:
            data = resp.json()
        except ValueError:
            return SearchResponse(error="SearXNG returned invalid JSON")
        if not isinstance(data, dict) or not isinstance(data.get("results", []), list):
            return SearchResponse(error="SearXNG returned an unreadable response")

        def items(key, kind):
            values = data.get(key)
            return [v for v in values if isinstance(v, kind)] if isinstance(values, list) else []

        out = SearchResponse(
            provider="searxng",
            results=[r for r in map(_to_result, data.get("results", [])) if r],
            answers=[a for a in items("answers", dict) if isinstance(a.get("answer"), str)
                     and isinstance(a.get("url", ""), str)],
            infoboxes=items("infoboxes", dict),
            suggestions=items("suggestions", str),
            corrections=items("corrections", str),
            unresponsive=[tuple(u) for u in items("unresponsive_engines", list)
                          if len(u) == 2 and all(isinstance(s, str) for s in u)],
        )
        return out

    async def autocomplete(self, q: str, timeout: float = 1.5) -> list:
        from archer import websearch
        source = websearch.suggestion_source()
        if not suggestion_eligible(q) or source == "off":
            return [q, []]
        key = q if source == "searxng" else f"{source}|{q}"
        hit = self._suggest_cache.get(key)
        if hit and time.monotonic() < hit[0]:
            return hit[1]
        task = self._suggest_pending.get(key)
        if task is None:
            task = asyncio.create_task(self._autocomplete(q, timeout, source, key))
            self._suggest_pending[key] = task
            task.add_done_callback(lambda done: self._suggest_pending.pop(key, None))
        # A disconnected page must not cancel a lookup the address bar also awaits.
        return await asyncio.shield(task)

    async def _autocomplete(self, q: str, timeout: float, source: str = "searxng", key: str = "") -> list:
        from archer import websearch
        try:
            if source == "searxng" and self._probe_local and (local_starting() or _local_down()):
                data = await websearch.suggest(self._client, "duckduckgo", q, timeout)
            elif source == "searxng":
                try:
                    resp = await self._client.get(_endpoint("/autocompleter"), params={"q": q}, timeout=timeout)
                    resp.raise_for_status()
                    data = resp.json()
                except (httpx.HTTPError, ValueError):
                    data = await websearch.suggest(self._client, "duckduckgo", q, timeout)  # SearXNG down or limited
            else:
                data = await websearch.suggest(self._client, source, q, timeout)
        except (httpx.HTTPError, ValueError):
            return [q, []]
        if not isinstance(data, list) or len(data) < 2 or not isinstance(data[1], list):
            return [q, []]
        terms = suggestion_terms(data[1], q)
        result: list = [q, []]
        if terms:
            # Keep relevance aligned after filtering; do not forward navigation metadata.
            metadata = data[4] if len(data) > 4 and isinstance(data[4], dict) else {}
            scores = metadata.get("google:suggestrelevance")
            relevance = []
            for rank, term in enumerate(terms):
                index = next(i for i, raw in enumerate(data[1]) if isinstance(raw, str) and raw.strip() == term)
                score = scores[index] if isinstance(scores, list) and index < len(scores) else None
                relevance.append(score if type(score) is int and 0 <= score <= 1000 else 600 - rank)
            result = [q, terms, [], [], {"google:suggestrelevance": relevance}]
        if len(self._suggest_cache) >= _CACHE_MAX:
            self._suggest_cache.pop(next(iter(self._suggest_cache)))
        self._suggest_cache[key or q] = (time.monotonic() + (SUGGEST_TTL if terms else 5), result)
        return result


SearXNG = Search  # the name earlier code and tests import


async def background_search(search, *args):
    token = _background.set(True)
    try:
        return await search.search(*args)
    finally:
        _background.reset(token)


async def research_search(search, *args) -> SearchResponse:
    token = _research_context.set(True)
    try:
        return await search.search(*args)
    finally:
        _research_context.reset(token)
