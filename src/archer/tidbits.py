"""Tidbits: the cards Archer shows above the results, grouped the way a person thinks of them.

Each tidbit names the hero templates (`heroes/<kind>.html`) and the Wikipedia panel kinds
(`wiki.KINDS`, plus the kinds `wiki._kind` assigns) it covers. The companion app's Tidbits pane
draws one switch per tidbit; the setting `tidbits_off` lists the ones switched off, so a tidbit
added later starts switched on. Nothing here imports the rest of Archer: config.py reads it.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Tidbit:
    key: str
    group: str  # "answers" or "panels"
    label: str
    help: str
    icon: str  # a symbol in templates/ui_icons.html, for the companion app's switch
    heroes: tuple[str, ...] = ()
    entities: tuple[str, ...] = ()


GROUPS = (
    ("answers", "Instant answers", "Worked out from what you typed, or from one quick lookup."),
    ("panels", "Topic panels", "The card beside the results when a search names something: a film, a person, a team."),
)

TIDBITS = (
    # ------------------------------------------------------------- instant answers
    Tidbit("calculator", "answers", "Calculator", "Sums, equations solved step by step, and graphs of a function.", "u-calculator",
           heroes=("calc", "solve", "graph")),
    Tidbit("units", "answers", "Unit conversions", "Lengths, weights, temperatures, data sizes and the rest.", "u-ruler", heroes=("unit",)),
    Tidbit("currency", "answers", "Currency conversions", "Exchange rates your search provider answers with.", "u-swap", heroes=("currency",)),
    Tidbit("crypto", "answers", "Crypto prices", "A coin's price and its week, from CoinGecko.", "u-coins", heroes=("crypto",)),
    Tidbit("weather", "answers", "Weather and sunrise", "The forecast, sunrise and sunset, and the weather on a place's panel. From Open-Meteo.", "u-weather",
           heroes=("weather", "sun")),
    Tidbit("time", "answers", "Local time", "The time in a city or country.", "u-clock", heroes=("time",)),
    Tidbit("define", "answers", "Definitions", "A word's meanings from Wiktionary.", "u-pen", heroes=("define",)),
    Tidbit("translate", "answers", "Translations", "Short phrases into another language, from MyMemory.", "u-languages", heroes=("translate",)),
    Tidbit("places", "answers", "Nearby places", "Cafés, ATMs and the like near home or a place you name, on a map.", "u-pin", heroes=("places",)),
    Tidbit("tracking", "answers", "Parcel tracking", "A link to the carrier when you search a tracking number.", "u-package", heroes=("track",)),
    Tidbit("tools", "answers", "Timers and metronome", "A timer, stopwatch or metronome right on the page.", "u-timer", heroes=("timer", "metronome")),
    Tidbit("finance", "answers", "Loan, BMI and tip calculators", "Small calculators you fill in.", "u-scale", heroes=("finance",)),
    Tidbit("handy", "answers", "Colours, timestamps and random picks", "Colour codes, Unix times, dice, coins and random numbers.", "u-palette",
           heroes=("color", "timestamp", "random")),
    Tidbit("answer", "answers", "Quick answers", "A short answer from DuckDuckGo above the results, when one comes back.", "u-info", heroes=("answer",)),

    # --------------------------------------------------------------- topic panels
    Tidbit("people", "panels", "People and characters", "Who someone is, with key facts and recent news.", "u-user", entities=("person", "character")),
    Tidbit("film", "panels", "Films and TV", "Posters, cast, an actor's filmography and where to watch.", "u-film", entities=("film", "tv")),
    Tidbit("books", "panels", "Books", "Author, dates and other works.", "u-book", entities=("book",)),
    Tidbit("music", "panels", "Music and songs", "Artists, albums, and a song you can play.", "u-music", heroes=("song",), entities=("music",)),
    Tidbit("games", "panels", "Video games", "Steam price, reviews, players, screenshots and PC requirements.", "u-gamepad", entities=("game",)),
    Tidbit("motorsport", "panels", "Motorsport", "F1 drivers and teams, races, circuits with their track map, and cars.", "u-helmet",
           entities=("f1driver", "f1team", "race", "circuit", "car")),
    Tidbit("sports", "panels", "Clubs and leagues", "Tables, results, fixtures and squads from ESPN.", "u-ball", entities=("club", "league")),
    Tidbit("esports", "panels", "Esports", "Teams, players and VCT seasons.", "u-trophy", heroes=("vct",), entities=("esteam", "esplayer")),
    Tidbit("aimodels", "panels", "AI models", "Benchmark scores and API prices.", "u-cpu", heroes=("aimodel",)),
    Tidbit("products", "panels", "Products", "Prices from stores, review scores and photos.", "u-tag", heroes=("product",), entities=("product",)),
    Tidbit("geography", "panels", "Places and countries", "Cities, countries and landmarks.", "u-globe", entities=("place", "country", "landmark")),
    Tidbit("orgs", "panels", "Companies and software", "Organisations, their sites and software.", "u-building", entities=("org", "software")),
    Tidbit("science", "panels", "Science and health", "Species, chemicals and diseases.", "u-flask", entities=("species", "chemical", "disease")),
    Tidbit("topics", "panels", "Everything else", "Holidays and any other topic Wikipedia has an article on.", "u-landmark", entities=("holiday", "thing")),
)
KEYS = tuple(t.key for t in TIDBITS)
BY_HERO = {kind: t.key for t in TIDBITS for kind in t.heroes}
BY_ENTITY = {kind: t.key for t in TIDBITS for kind in t.entities}


def normalize(value: str) -> str:
    """The stored list in TIDBITS order, unknown and repeated names dropped."""
    off = {part.strip().casefold() for part in (value or "").split(",")}
    return ",".join(key for key in KEYS if key in off)


def key_for(kind: str, data: dict | None = None) -> str | None:
    """The tidbit a hero belongs to. An entity panel of a kind not listed falls under "topics"."""
    if kind == "entity":
        return BY_ENTITY.get((data or {}).get("kind", ""), "topics")
    return BY_HERO.get(kind)


def enabled(off: str, kind: str, data: dict | None = None) -> bool:
    key = key_for(kind, data)
    return not key or key not in off.split(",")


def any_panel(off: str) -> bool:
    """Whether any topic panel is on, so a Wikipedia lookup could be shown."""
    hidden = off.split(",")
    return any(t.key not in hidden for t in TIDBITS if t.group == "panels")
