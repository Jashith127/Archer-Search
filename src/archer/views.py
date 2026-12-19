"""Builds the results-page view model: SearXNG results plus one hero module per query type."""

import asyncio
import logging
import re
from dataclasses import dataclass, field, replace
from urllib.parse import urlsplit

import httpx

from archer import music, tidbits, warm
from archer.music import key as _music_key, spotify_from_results
from archer.sources.lyrics import clean_title
from archer.config import settings
from archer.imagerank import rank_images
from archer.quality import canonical, destination_evidence, joined_spelling, site_label
from archer.query import PLACE_TYPES, Query, classify
from archer.searxng import Result, SearchResponse, SearXNG, suggestion_terms
from archer.sources import aimodels, crypto, dictionary, f1, fx, modelprices, places, products, translate, weather, wiki
from archer.utilities import parse_currency_answer

log = logging.getLogger("archer")

TABS = {"all": "general", "images": "images", "news": "news", "videos": "videos"}
DISCUSSION_HOSTS = re.compile(
    r"(^|\.)(reddit\.com|stackoverflow\.com|stackexchange\.com|superuser\.com|serverfault\.com|"
    r"askubuntu\.com|quora\.com|news\.ycombinator\.com|lemmy\.\w+|discourse\.\w+)$"
)
NEWS_KINDS = {"person", "org", "film", "tv", "music", "place", "country", "software", "landmark"}
IMAGE_KINDS = {"person", "place", "species", "thing", "music", "landmark", "country", "character"}
WEATHER_KINDS = {"place", "landmark"}
# Heroes computed entirely from the query text (no network).
LOCAL_KINDS = {"calc", "unit", "color", "timestamp", "random", "timer", "metronome", "finance",
               "solve", "graph", "track", "vct"}


def navigation_target(text: str, results: list[Result]) -> dict | None:
    """The site a search names, when retrieval agrees: the top-ranked result is the front page of a
    domain spelled exactly like the whole query ("chatgpt" -> chatgpt.com/). Both signals are needed,
    so extra words ("chatgpt api pricing"), a deeper page or a subdomain show no card."""
    wanted = re.sub(r"[^a-z0-9]", "", text.casefold())
    top = results[0] if results else None
    if not top or len(wanted) < 3:
        return None
    address = urlsplit(top.url)
    labels = (address.hostname or "").removeprefix("www.").split(".")
    if address.path.strip("/") or address.query or labels[0] != wanted or site_label(top.host) != wanted:
        return None
    # The site's own spelling ("ChatGPT") from its title, else the domain's.
    parts = [p.strip() for p in re.split(r"\s+[|–—:·-]\s+|:\s", top.title) if p.strip()]
    named = next((p for p in parts if re.sub(r"[^a-z0-9]", "", p.casefold()) == wanted),
                 parts[0] if parts and len(parts[0]) <= 60
                 and re.sub(r"[^a-z0-9]", "", parts[0].casefold())[:4] == wanted[:4]
                 else wanted.title() if len(text.split()) == 1 else ".".join(labels))
    return {"title": named, "url": top.url, "host": ".".join(labels)}


@dataclass
class Hero:
    kind: str  # template name under templates/heroes/
    data: dict


@dataclass
class View:
    q: str
    tab: str
    page: int
    query: Query
    hero: Hero | None = None
    results: list[Result] = field(default_factory=list)
    discussions: list[Result] = field(default_factory=list)
    lazy: dict = field(default_factory=dict)
    response: SearchResponse | None = None
    related: list[str] = field(default_factory=list)
    hero_failed: str | None = None  # source name when the hero's data source failed
    remembered: str = ""  # a meaning chosen on an earlier search of this name, applied again
    # Set when the results went out before the knowledge panel (build(defer=True)): awaiting it fills
    # in the hero and the final `lazy`; `early_lazy` is what the first part of the page already drew.
    pending: asyncio.Task | None = None
    early_lazy: dict = field(default_factory=dict)


_FAILED = object()


async def _safe(coro, what: str):
    """Await a hero builder; on upstream failure log it and return _FAILED (not None = "no card")."""
    try:
        return await coro
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        # HTTP exception strings include query parameters; keep query text out of logs.
        log.warning("%s failed: %s", what, type(exc).__name__)
        return _FAILED


# ------------------------------------------------------------ hero builders

async def _place_hero(ext: httpx.AsyncClient, query: Query) -> Hero | None:
    loc = await weather.geocode(ext, query.data["place"] or settings.home_location)
    if not loc:
        return None
    label = weather.place_label(loc)
    if query.kind == "weather":
        return Hero("weather", {**await weather.forecast(ext, loc["latitude"], loc["longitude"]), "place": label})
    if query.kind == "sun":
        data = await weather.sun(ext, loc["latitude"], loc["longitude"])
        return Hero("sun", {**data, "place": label, "event": query.data["event"]})
    t = weather.local_time(loc.get("timezone", ""))
    return Hero("time", {**t, "place": label}) if t else None


async def _define(ext: httpx.AsyncClient, query: Query) -> Hero | None:
    data = await dictionary.define(ext, query.data["word"])
    return Hero("define", data) if data else None


async def _translate(ext: httpx.AsyncClient, query: Query) -> Hero | None:
    data = await translate.translate(ext, query.data["text"], query.data["lang"])
    return Hero("translate", {**data, "target_name": query.data["lang_name"]}) if data else None


async def _crypto(ext: httpx.AsyncClient, query: Query) -> Hero | None:
    data = await crypto.price(ext, query.data["coin"], query.data["fiat"])
    return Hero("crypto", data) if data else None


async def home_coords(ext: httpx.AsyncClient) -> tuple[float, float] | None:
    loc = await weather.geocode(ext, settings.home_location)
    return (loc["latitude"], loc["longitude"]) if loc else None


async def places_payload(ext: httpx.AsyncClient, cat: str, area: str, near_me: bool) -> dict:
    """Data for the lazily loaded places module (see /api/places). Raises on upstream failure."""
    key, value, label = PLACE_TYPES[cat]
    loc = await places.area(ext, area or settings.home_location, await home_coords(ext))
    if not loc:
        return {"error": f"OpenStreetMap doesn't know a place called “{area}”."}
    radius = 1500 if near_me or loc["small"] else 3500
    found, source = await places.nearby(ext, key, value, loc["lat"], loc["lon"], radius)
    lat, lon = loc["lat"], loc["lon"]
    return {"label": label, "area": loc["label"], "radius_km": radius / 1000, "places": found, "source": source,
            "map": f"https://www.openstreetmap.org/?mlat={lat:.5f}&mlon={lon:.5f}#map=15/{lat:.5f}/{lon:.5f}"}


def _places_hero(query: Query, response: SearchResponse) -> Hero:
    """Header now, places later: Overpass can take 10–15 s, which must not hold the page."""
    d = query.data
    typed = d["area"]
    fixed = places.correct_area(typed, [f"{r.title} {r.content}" for r in response.results[:10]]) if typed else None
    return Hero("places", {**d, "area": fixed or typed, "typed_area": typed if fixed else ""})


def _hint_ok(data: dict, hint: tuple[str, str] | None) -> bool:
    """Whether a panel of `kind` is what "… show" / "… valorant" asked for. "esports" (and "esports:<game>")
    is a team or a player alike."""
    if not hint:
        return True
    kind = data["kind"]
    wanted = hint[0].split(":", 1)[0]
    if wanted == kind == "music" and hint[1] in ("song", "album"):
        return data.get("music_form") == hint[1]
    return kind in ("esteam", "esplayer") if wanted == "esports" else kind == wanted


def _for_game(hero: Hero | None, hint: tuple[str, str] | None) -> Hero | None:
    """"t1 valorant": the organisation's panel, drawn for the game the search named."""
    if not hero or hero.kind != "entity" or not hint or ":" not in hint[0]:
        return hero
    data = hero.data
    if data.get("kind") not in ("esteam", "esplayer") or not data.get("esports"):
        return hero
    from archer.sources import esports
    game = hint[0].split(":", 1)[1]
    info = esports.GAME_INFO.get(game)
    if not info or data["esports"]["game"] == game:
        return hero
    games = [info] + [g for g in data["esports"]["games"] if g["key"] != game]
    return Hero("entity", {**data, "esports": {**data["esports"], "game": game, "games": games, "color": info["color"]}})


async def _entity(ext: httpx.AsyncClient, query: Query, resolve_first: bool = False) -> Hero | None:
    lookup = wiki.resolve_identity if resolve_first else wiki.lookup
    if f1.is_series(query.text):
        return await _about(ext, "Formula One", resolve_first)
    if query.entity_hint:
        # "archer show": search for the TV series by name; the bare "Archer" is Archery.
        kind, words = query.entity_hint
        data = await lookup(ext, f"{query.entity_candidate} {words}")
        if data and _hint_ok(data, query.entity_hint):
            return Hero("entity", data)
    data = await lookup(ext, query.entity_candidate)
    if data and not _hint_ok(data, query.entity_hint):
        return None  # the wrong kind of thing; the web results may still name the right article
    return Hero("entity", data) if data else None


async def _about(ext: httpx.AsyncClient, title: str, resolve_first: bool = False) -> Hero | None:
    lookup = wiki.resolve_identity if resolve_first else wiki.lookup
    data = await lookup(ext, title)
    return Hero("entity", data) if data else None


def _site_name(host: str) -> str:
    """"apple" for apple.com / www.apple.co.in: the name a brand's own domain spells."""
    labels = host.removeprefix("www.").split(".")
    while len(labels) > 1 and labels[-1] in ("com", "org", "net", "co", "in", "uk", "io", "tv", "us", "de", "fr", "jp", "au", "ca"):
        labels.pop()
    return labels[-1] if labels else ""


def _ranked_titles(core: str, results: list[Result]) -> list[str]:
    ranked = []
    for r in results[:10]:
        title = wiki.article_title(r.url)
        if title and wiki.matches(core, title) and title not in ranked:
            ranked.append(title)
    return ranked


def _brand_site_first(core: str, results: list[Result]) -> bool:
    top = results[0] if results else None
    return bool(top and not wiki.article_title(top.url) and _site_name(top.host) == re.sub(r"[^a-z0-9]", "", core.lower()))


def _race_link(result: Result, event: str) -> int:
    if result.host == "formula1.com" and "/racing/" in result.url and event.casefold() in result.title.casefold():
        return 2
    title = wiki.article_title(result.url)
    return int(bool(title and f1.same_race(title, event)))


def _race_evidence(query: Query, results: list[Result]) -> str:
    if query.entity_hint or not (event := f1.event_phrase(query.text)):
        return ""
    return event if any(_race_link(r, event) for r in results[:10]) else ""


async def _none() -> None:
    return None


def _racing_title(ext: httpx.AsyncClient, query: Query, results: list[Result]):
    urls = tuple(r.url for r in results[:8] if r.host == "formula1.com")
    return warm.shared(("f1 title", query.text.casefold(), urls),
                       lambda: _safe(f1.title_for_query(ext, query.text, urls), "jolpica"))


def _site_title(ext: httpx.AsyncClient, url: str, core: str):
    return warm.shared(("site title", url, core.casefold()), lambda: _safe(wiki.title_for_site(ext, url, core), "wikidata site"))


async def _settle_meaning(ext: httpx.AsyncClient, query: Query, hero: Hero | None, results: list[Result],
                          about: str = "", resolve_first: bool = False) -> Hero | None:
    """Pick the meaning people searching this usually want, and list the others.

    Wikipedia's exact title is often the dictionary sense ("Dune" the landform, "Apple" the fruit,
    "Archer" redirecting to Archery). The web results already rank meanings by what people want,
    so the panel follows them: a brand's own site at #1 means its company (Wikidata's official-
    website property), otherwise the first Wikipedia article about this name. The meanings left
    over become "Other meanings" chips; `about` (from a chip) pins one and skips the choice.
    """
    lookup = wiki.resolve_identity if resolve_first else wiki.lookup
    current = hero.data if hero and hero.kind == "entity" else None
    if hero and not current:
        return hero  # an AI model card or similar: not a Wikipedia meaning
    core, hint = query.entity_candidate, query.entity_hint
    ranked = _ranked_titles(core, results)  # Wikipedia articles about this name, in the web's order
    picks, event = [], ""

    def plausible(data: dict) -> bool:
        if about or hint or not f1.event_phrase(query.text) or data["kind"] != "game":
            return True
        # A game whose title adds words (for instance "Super") may be an alternative.
        title = re.sub(r"\s*\([^)]*\)\s*$", "", data["title"])
        return f1.event_phrase(title).casefold() == f1.event_phrase(query.text).casefold()

    if not about:
        # A current F1 team or driver named in the search's own words ("mercedes petronas amg f1 team")
        # comes first; Wikipedia's title rarely contains every one of those words.
        brand = _brand_site_first(core, results)
        event = _race_evidence(query, results)
        racing, site = await asyncio.gather(_racing_title(ext, query, results) if not event and not hint else _none(),
                                            _site_title(ext, results[0].url, core) if brand else _none())
        if event:
            picks.append(event)
        elif racing and racing is not _FAILED:
            picks.append(racing)
        if site and site is not _FAILED:
            picks.append(site)
        # Typed apart, written as one ("vision quest", VisionQuest): when the results name it that way,
        # that is the meaning, ahead of Wikipedia's article for the two words (a ritual).
        if core and not hint and (joined := joined_spelling(core, [r.title for r in results[:8]])):
            picks.append(joined)
        picks += ranked[:1]
    chosen = current if current and plausible(current) else None
    replaced = current if not chosen else None
    for title in picks:
        if chosen and title.lower() == chosen["title"].lower():
            break
        data = await _safe(lookup(ext, title), "wikipedia")
        if (data and data is not _FAILED and _hint_ok(data, hint) and plausible(data)
                and (not event or title != event or data["kind"] == "race")
                and data["title"] != (chosen or {}).get("title")):
            chosen, replaced = data, chosen or replaced
            break
    if not chosen:
        return None
    others, seen = [], {chosen["title"].lower()}
    if replaced:
        others.append({"title": replaced["title"], "desc": replaced.get("description", "")})
        seen.add(replaced["title"].lower())
    for title in ranked:
        if title.lower() not in seen:
            seen.add(title.lower())
            others.append({"title": title, "desc": ""})
    # Cached panels are shared between searches: copy before adding this search's chips.
    official_race = next((r.url for r in results[:10] if event and _race_link(r, event) == 2), "")
    return Hero("entity", {**chosen, "others": others[:4], "corrected": chosen["corrected"] and chosen is current,
                           "official_race": official_race if chosen["kind"] == "race" else ""})


async def _ai_model_or_entity(ext: httpx.AsyncClient, query: Query, resolve_first: bool = False) -> Hero | None:
    """AI models match a local Epoch AI catalog first; anything else falls through to Wikipedia."""
    if aimodels.might_name_model(query.text):
        if (cat := await aimodels.ensure(ext)) and (model := aimodels.find(cat, query.text)):
            prices, rate = await asyncio.gather(modelprices.ensure(ext), fx.usd_rate(ext, settings.home_currency))
            return Hero("aimodel", aimodels.panel(cat, model, prices=prices, rate=rate))
    if aimodels.looks_like_model(query.text):
        # Too new for Epoch's benchmarks: OpenRouter may already list it, with its price and context.
        cat, _ = await asyncio.gather(aimodels.ensure(ext), modelprices.ensure(ext))
        if not (cat and aimodels.find(cat, query.text)) and \
                (listing := modelprices.listing(query.text, aimodels.FILLER)):
            rate = await fx.usd_rate(ext, settings.home_currency)
            return Hero("aimodel", aimodels.unbenchmarked_panel(cat, listing, rate=rate))
    return await _entity(ext, query, resolve_first) if query.entity_candidate else None


def _product_hero(query: Query, hero: Hero | None, response: SearchResponse, related: list[str]) -> Hero | None:
    """A product panel when Wikidata calls the entity a product, or when stores list the model searched for."""
    entity = hero.data if hero and hero.kind == "entity" else None
    if hero and not entity:
        return None  # an AI model card or another dedicated hero
    name = query.entity_candidate or ""
    if entity and entity["kind"] == "product":
        return Hero("product", products.panel(name or entity["title"], response.results, entity=entity,
                                              intent=query.product_intent, related=related, home=settings.home_currency,
                                              country=settings.home_country))
    if entity and entity["kind"] != "thing" and products.Matcher(name)(entity["title"]):
        return None  # a film, person or company of this name, not something to buy
    if name and products.detect(name, response.results):
        return Hero("product", products.panel(name, response.results, intent=query.product_intent, related=related,
                                              home=settings.home_currency, country=settings.home_country))
    return None


ASYNC_HEROES = {"weather": _place_hero, "time": _place_hero, "sun": _place_hero, "define": _define,
                "translate": _translate, "crypto": _crypto}
# Named in the "couldn't load" notice when a hero's source fails.
SOURCES = {"weather": "Open-Meteo", "time": "Open-Meteo", "sun": "Open-Meteo", "define": "Wiktionary",
           "translate": "MyMemory", "crypto": "CoinGecko"}


def _quick_answer(response: SearchResponse) -> Hero | None:
    """DuckDuckGo instant answers that SearXNG passes through, shown as a featured-snippet card."""
    for answer in response.answers:
        text = (answer.get("answer") or "").strip()
        url = answer.get("url") or ""
        if answer.get("engine") == "duckduckgo" and len(text) > 40 and url.startswith("https://"):
            host = url.split("/")[2].removeprefix("www.")
            return Hero("answer", {"text": text, "url": url, "host": host})
    return None


def _song_from_results(query: str, results: list[Result]) -> Hero | None:
    if data := music.resolve(query, results):
        return Hero("song", data)


def _complete_song(hero: Hero, results: list[Result]) -> Hero:
    """Fill missing IDs without changing the cached Wikipedia entity."""
    data = hero.data
    title, artist = clean_title(data["title"]), data.get("music_artist", "")
    sources = [s for s in (data.get("player") or {}).get("sources", []) if "/album/" not in s["url"]]
    kinds = {s["kind"] for s in sources}
    if artist and "spotify" not in kinds and (track := spotify_from_results(results, title, artist)):
        sources.append({"kind": "spotify", "label": "Spotify", **track})
    if artist and "youtube" not in kinds and (video := music.video_for(results, title, artist, allow_uncredited=False)):
        sources.append({"kind": "youtube", "id": video, "label": "Music video",
                        "embed": f"https://www.youtube-nocookie.com/embed/{video}?autoplay=1&rel=0",
                        "thumb": f"https://i.ytimg.com/vi/{video}/hqdefault.jpg",
                        "url": f"https://www.youtube.com/watch?v={video}"})
    return Hero("entity", {**data, "player": {"sources": sources}, "music_title": title})


_SCREEN_HOSTS = re.compile(r"(^|\.)(imdb\.com|rottentomatoes\.com|tv\.apple\.com|netflix\.com|primevideo\.com|"
                           r"themoviedb\.org|justwatch\.com)$")
_MUSIC_HOSTS = re.compile(r"(^|\.)(genius\.com|azlyrics\.com|open\.spotify\.com|music\.apple\.com|songfacts\.com)$")


def _music_evidence(song: dict, results: list[Result]) -> tuple[bool, bool]:
    """(plausible, preferred) for reading a bare title as the song when a film or series shares it.
    Plausible: a playable song with a same-named album or corroborating recording metadata. Preferred: at
    least as many distinct sites in the top ten are about the music as about the screen title (sites,
    not pages: one catalogue listing a series twice is one vote). Web order alone favours the series."""
    music_sites, screen, album = set(), set(), False
    artist = _music_key(song["artist"])
    for result in results[:10]:
        article = wiki.article_title(result.url) or ""
        kind = article.rpartition("(")[2].casefold() if article.endswith(")") else ""
        if "album" in kind and _music_key(article.rpartition(" (")[0]) == _music_key(song["title"]):
            album = True
        if "album" in kind or "song" in kind or _MUSIC_HOSTS.search(result.host) or (
                result.host in ("youtube.com", "youtu.be")
                and (result.url == song["video_url"] or (artist and artist in _music_key(result.title)))):
            music_sites.add(result.host)
        elif "film" in kind or "series" in kind or _SCREEN_HOSTS.search(result.host):
            screen.add(result.host)
    playable = bool(song["spotify_id"] or song["video_id"] or song["apple_path"])
    plausible = playable and (album or music.strong_evidence(song, results))
    return plausible, plausible and len(music_sites) >= len(screen)


def _music_choice(query: Query, hero: Hero | None, results: list[Result]) -> Hero | None:
    hint = query.entity_hint
    if hint and hint != ("music", "song"):
        return hero
    current = hero.data if hero and hero.kind == "entity" else {}
    if not hint and current.get("kind") in ("film", "tv"):
        song = _song_from_results(query.text, results)
        if not song or _music_key(song.data["title"]) != _music_key(query.text):
            return hero
        plausible, preferred = _music_evidence(song.data, results)
        if preferred:
            song.data["other"] = current["title"]
            return song
        if plausible:  # the series stays; the song is one tap away, and the tap is remembered
            chip = {"title": song.data["title"] + " (song)", "desc": song.data["artist"]}
            return Hero("entity", {**current, "others": [chip, *current.get("others", [])][:4]})
        return hero
    song = _song_from_results(query.text, results)
    if not song or not hero:
        return song or hero
    if current and current.get("music_form") != "album":
        if current.get("music_form") == "song":
            if (_music_key(song.data["title"]) == _music_key(query.text)
                    and _music_key(clean_title(current["title"])) != _music_key(song.data["title"])
                    and music.strong_evidence(song.data, results)):
                return song
            return hero
        if (_music_key(query.text) == _music_key(song.data["title"])
                and music.strong_evidence(song.data, results)):
            song.data["other"] = current["title"]
            return song
        return hero
    if not current:
        return hero
    s = song.data
    album_title = current["title"].split(" (", 1)[0]
    artist = _music_key(s["artist"])
    album_source = spotify_from_results([r for r in results if "/album/" in r.url], s["title"], s["artist"], "album")
    if (_music_key(query.text) == _music_key(s["title"]) == _music_key(album_title)
            and (s["spotify_id"] or s["video_id"] or s["apple_path"])
            and (album_source or artist in _music_key(current.get("music_artist") or current.get("description", "")))):
        s["album"] = current["title"]
        return song
    return hero


# --------------------------------------------------------------------- build

# How long finished results wait for a knowledge panel that is still loading before going out without it.
HERO_GRACE = 0.016


async def build(searx: SearXNG, ext: httpx.AsyncClient, q: str, tab: str, page: int, about: str = "",
                defer: bool = False, on_hero=None, query: Query | None = None, on_progress=None) -> View:
    """Build the result list and give the complete card decision one grace window."""

    query = query or classify(q, settings.home_currency)
    view = View(q=query.text, tab=tab, page=page, query=query)
    first_page_all = tab == "all" and page == 1

    hero_task = None
    if first_page_all:
        if query.kind in LOCAL_KINDS:
            if shown(query.kind):
                view.hero = Hero(query.kind, query.data)
        elif builder := ASYNC_HEROES.get(query.kind):
            # A tidbit switched off skips its lookup; the page is plain results.
            if shown(query.kind):
                hero_task = _safe(builder(ext, query), query.kind)
        elif query.kind in ("general", "question") and not tidbits.any_panel(settings.tidbits_off):
            pass  # every topic panel is off: no Wikipedia lookup
        elif query.kind in ("general", "question") and about:
            hero_task = _safe(_about(ext, about, True), "wikipedia")
        elif query.kind in ("general", "question"):
            hero_task = _safe(_ai_model_or_entity(ext, query, True), "wikipedia")

    hero_future = asyncio.create_task(hero_task) if hero_task else None
    pending = None
    try:
        response = await searx.search(query.text, TABS[tab], page)
        view.response = response
        view.related = suggestion_terms(response.suggestions, view.q)
        _results(view, query, response)

        async def finish() -> View:
            # Keep intermediate candidates off the view used by the streaming template.
            settled = replace(view)
            # Qualified, playable recordings need no Wikipedia disambiguation.
            if (first_page_all and not about and query.kind in ("general", "question")
                    and query.entity_hint in (None, ("music", "song")) and shown("song")
                    and (direct := _song_from_results(query.text, response.results))
                    and music.explicit(query.text, direct.data)):
                settled.hero = direct
                if hero_future:
                    hero_future.cancel()
                    await asyncio.gather(hero_future, return_exceptions=True)
            elif hero_future:
                _take_hero(settled, query, await hero_future)
            await _hero_phase(settled, ext, query, response, about, on_progress)
            _drop_hidden(settled, query, response)
            settled.lazy = _lazy(settled, query)
            if on_hero and settled.hero:
                on_hero(settled)
            return settled

        pending = asyncio.create_task(finish())
        if defer and first_page_all and (hero_future or (query.entity_candidate and tidbits.any_panel(settings.tidbits_off))):
            await asyncio.wait([pending], timeout=HERO_GRACE)
            if not pending.done():
                view.lazy = _lazy(view, query)
                view.early_lazy = dict(view.lazy)
                view.pending = pending
                return view
        return await pending
    finally:
        if view.pending is None:
            for task in (pending, hero_future):
                if task and not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)


def shown(kind: str, data: dict | None = None) -> bool:
    """Whether the tidbit a hero belongs to is switched on in the companion app."""
    return tidbits.enabled(settings.tidbits_off, kind, data)


def _drop_hidden(view: View, query: Query, response: SearchResponse) -> None:
    """Remove a hero whose tidbit is off. A hidden panel leaves room for a quick answer, if that is on."""
    if view.hero and not shown(view.hero.kind, view.hero.data):
        view.hero = None
        if query.kind in ("question", "general") and (answer := _quick_answer(response)) and shown(answer.kind):
            view.hero = answer


def _take_hero(view: View, query: Query, hero) -> None:
    if hero is _FAILED:
        # Say so instead of silently dropping the card (entity panels are optional, so stay quiet).
        if query.kind in SOURCES:
            view.hero_failed = SOURCES[query.kind]
    else:
        view.hero = hero


async def _hero_phase(view: View, ext: httpx.AsyncClient, query: Query, response: SearchResponse, about: str, on_progress=None) -> None:
    """Everything that decides the page's one hero once the search has answered."""
    if view.hero and view.hero.kind == "song":
        return
    if not (view.tab == "all" and view.page == 1):
        return
    if query.kind in ("general", "question") and (query.entity_candidate or about) \
            and (view.hero is None or view.hero.kind == "entity"):
        if not query.entity_candidate:  # a chip on a longer query: still offer the way back
            query.entity_candidate = about
        view.hero = await _settle_meaning(ext, query, view.hero, response.results, about, True)
        if view.hero and "_resolved" in view.hero.data:
            identity = view.hero.data
            # The choice is final. The raw claims can be published as soon as they are formatted,
            # while referenced names and flags arrive independently.
            selected = {key: identity[key] for key in ("others", "corrected", "official_race") if key in identity}
            def publish(data):
                if on_progress and shown("entity", data):
                    on_progress({**data, **selected})
            if shown("entity", identity):
                data = await _safe(wiki.enrich_identity(ext, identity, publish), "wikipedia")
                view.hero = Hero("entity", {**data, **selected}) if data and data is not _FAILED else None
            else:
                view.hero = None
        view.hero = _for_game(view.hero, query.entity_hint)
    if query.kind == "general" and query.entity_candidate:
        view.hero = _product_hero(query, view.hero, response, view.related) or view.hero
    if not about and query.kind in ("general", "question"):
        view.hero = _music_choice(query, view.hero, response.results)
    elif about.casefold().endswith(" (song)") and not view.hero:
        title = about[:-7].strip()
        if song := _song_from_results(title, response.results):
            if _music_key(song.data["title"]) == _music_key(title):
                view.hero = song
    if about and view.hero and view.hero.kind == "entity" and view.hero.data.get("music_form") == "album":
        if song := _music_choice(query, view.hero, response.results):
            if song.kind == "song":
                view.hero = Hero("entity", {**view.hero.data, "song_about": song.data["title"] + " (song)"})
    if view.hero and view.hero.kind == "entity" and view.hero.data.get("music_form") == "song":
        view.hero = _complete_song(view.hero, response.results)
    if query.kind == "places":
        view.hero = _places_hero(query, response)
    if not view.hero:
        for answer in response.answers:
            if answer.get("engine") == "currency" and (cur := parse_currency_answer(answer.get("answer", ""))):
                view.hero = Hero("currency", cur)
                break
    if not view.hero and query.kind in ("question", "general"):
        view.hero = _quick_answer(response)


def dedupe(results: list[Result]) -> list[Result]:
    """Drop repeats: the same page under another URL form, or the same title on the same site
    (docs that serve one page at /beta/... and /..., mirrors of one article). The first, best-ranked copy stays."""
    seen, out = set(), []
    for r in results:
        keys = {canonical(r.url), (r.host.casefold(), " ".join(r.title.split()).casefold())}
        if keys & seen:
            continue
        seen |= keys
        out.append(r)
    return out


def _results(view: View, query: Query, response: SearchResponse) -> None:
    results = dedupe(response.results) if view.tab in ("all", "news") else list(response.results)
    if view.tab == "all":
        if event := _race_evidence(query, results):
            results.sort(key=lambda r: -_race_link(r, event))
        else:
            results.sort(key=lambda result: -destination_evidence(query.text, result))
        view.discussions = [r for r in results if DISCUSSION_HOSTS.search(r.host)][:4]
        # A forum search should still have ordinary, clickable ranked links.
        if len(view.discussions) >= 2 and len(view.discussions) < len(results) and not re.search(
                r"\b(reddit|forum|forums|discussion|discussions|quora|stackoverflow)\b", query.text, re.I):
            ids = {id(r) for r in view.discussions}
            results = [r for r in results if id(r) not in ids]
        else:
            view.discussions = []
    if view.tab == "images":
        results = rank_images(query.text, results)
    view.results = results


def _lazy(view: View, query: Query) -> dict:
    if not (view.tab == "all" and view.page == 1):
        return {}
    entity = view.hero.data if view.hero and view.hero.kind == "entity" else None
    kind = entity["kind"] if entity else None
    product = view.hero.data if view.hero and view.hero.kind == "product" else None
    return {
        "news": bool(query.wants_news or kind in NEWS_KINDS or (view.hero and view.hero.kind in ("aimodel", "product"))),
        "videos": query.wants_videos,
        "images": query.wants_images or kind in IMAGE_KINDS,
        "works": {"qid": entity["qid"], "role": entity["works_role"]}
        if entity and entity.get("works_role") in ("author", "performer") else None,
        "filmography": {"qid": entity["qid"], "tmdb": entity.get("tmdb_person", "")}
        if entity and entity.get("works_role") == "cast" else None,
        "cast": {"qid": entity["qid"], "media": entity["watch"]["media"], "tmdb": entity["watch"]["tmdb"],
                 "names": entity.get("cast", [])} if kind in ("film", "tv") and entity.get("watch") else None,
        "weather_at": entity["coords"] if kind in WEATHER_KINDS and entity.get("coords") and shown("weather") else None,
        # More prices and reviews (two cached searches) and a picture gallery, after the page is up.
        "product": {"name": product["name"], "q": query.text} if product else None,
    }
