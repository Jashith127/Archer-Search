"""Controlled /search upstreams for browser timing and relevance checks."""
import asyncio
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from time import perf_counter

import httpx
import uvicorn

from archer import browser_history
from archer.app import app
from archer.config import settings
from archer.searxng import Search
from archer.sources import aimodels, f1, wiki
from motorsport_browser_server import CLAIMS, PAGES, claim, reply as motorsport
from test_meanings import WEB, result, upstream as meanings, wp

PORT = 4759
GATES = {stage: asyncio.Event() for stage in ("dune", "weather in Bengaluru")}


@app.post("/fixture/release/{stage}")
async def release(stage: str):
    if stage in GATES:
        GATES[stage].set()
    return {"released": stage in GATES}


async def enrichment_delay(stage: str):
    if os.environ.get("ARCHER_FIXTURE_GATE"):
        await asyncio.wait_for(GATES[stage].wait(), timeout=25)
    else:
        await asyncio.sleep(1.25)


PAGES["Super Monaco GP"] = ("Q99901", "Racing video game", "wide", "A racing video game.")
CLAIMS["Q99901"] = {"P31": [claim("Q7889")]}
PAGES["Circuit de Monaco"] = ("Q171400", "Street circuit in Monaco", "wide", "The street circuit in Monaco.")
CLAIMS["Q171400"] = {"P31": [claim("Q2338524")]}
PAGES.update({
    "British Grand Prix": ("Q99902", "Formula One race", "wide", "A Formula One race at Silverstone."),
    "Kimi Antonelli": ("Q99903", "Italian racing driver", "tall", "A Formula One driver."),
    "Mercedes-Benz in Formula One": ("Q99904", "Formula One constructor", "wide", "The Mercedes Formula One team."),
    "Mercedes F1 W11": ("Q99905", "Formula One car", "wide", "A Mercedes Formula One car."),
    "F1 (film)": ("Q99906", "Film", "wide", "A film about Formula One racing."),
    "Californication (album)": ("Q99907", "Album by Red Hot Chili Peppers", "wide", "An album by Red Hot Chili Peppers."),
    "Californication (TV series)": ("Q99908", "Television series", "wide", "An American television series."),
    "Lewis Carroll": ("Q99909", "Writer", "tall", "Author of Alice's Adventures in Wonderland."),
    "Mercedes-Benz": ("Q99910", "Car manufacturer", "wide", "A car manufacturer."),
})
for qid, types in {
    "Q99902": ["Q108886259"], "Q99903": ["Q5"], "Q99904": ["Q10497835"], "Q99905": ["Q3231690"],
    "Q99906": ["Q11424"], "Q99907": ["Q482994"], "Q99908": ["Q5398426"], "Q99909": ["Q5"], "Q99910": ["Q4830453"],
}.items():
    CLAIMS[qid] = {"P31": [claim(t) for t in types]}
CLAIMS["Q99903"]["P106"] = [claim("Q10841764")]
CLAIMS["Q99904"]["P856"] = [claim("https://www.mercedesamgf1.com/")]
CLAIMS["Q99907"]["P2205"] = [claim("1234567890ABCDEFGHIJKA")]

GAME = result(wp("Super Monaco GP"), "Super Monaco GP")
RACE = result(wp("Monaco Grand Prix"), "Monaco Grand Prix")
OFFICIAL = result("https://www.formula1.com/en/racing/2026/monaco", "Monaco Grand Prix 2026 | Formula 1")
WEB.update({
    "monaco gp": [GAME, OFFICIAL, RACE],
    "super monaco gp": [GAME, RACE],
    "monaco circuit": [result(wp("Circuit de Monaco"), "Circuit de Monaco"), RACE],
    "weather in Bengaluru": [result("https://www.imd.gov.in/", "India Meteorological Department")],
    "british gp": [result("https://www.formula1.com/en/racing/2026/great-britain", "British Grand Prix | Formula 1")],
    "Andrea Kimi Antonelli": [result("https://www.formula1.com/en/drivers/kimi-antonelli", "Kimi Antonelli | Formula 1"),
                             result(wp("Kimi Antonelli"), "Kimi Antonelli")],
    "Lewis Hamilton": [result("https://www.formula1.com/en/drivers/lewis-hamilton", "Lewis Hamilton | Formula 1")],
    "Lewis Carroll": [result(wp("Lewis Carroll"), "Lewis Carroll"),
                      result("https://www.formula1.com/en/drivers/lewis-hamilton", "Lewis Hamilton | Formula 1")],
    "mercedes amg f1": [result("https://www.mercedesamgf1.com/", "Mercedes-AMG PETRONAS F1 Team"),
                        result(wp("Mercedes-Benz in Formula One"), "Mercedes-Benz in Formula One")],
    "mercedes f1 w11": [result(wp("Mercedes F1 W11"), "Mercedes F1 W11")],
    "mercedes": [result(wp("Mercedes-Benz"), "Mercedes-Benz")],
    "F1": [result("https://www.formula1.com/", "Formula 1")],
    "Formula One": [result("https://www.formula1.com/", "Formula 1")],
    "F1 film": [result(wp("F1 (film)"), "F1 (film)")],
    "chatgpt": [result("https://chatgpt.com/", "ChatGPT")],
    "chatgpt api pricing": [result("https://openai.com/api/pricing/", "API pricing | OpenAI")],
    "deepseek": [result("https://www.deepseek.com/", "DeepSeek"), result("https://chat.deepseek.com/", "DeepSeek Chat"),
                 result("https://platform.deepseek.com/", "DeepSeek Platform")],
    "deepseek documentation": [result("https://api-docs.deepseek.com/", "DeepSeek API Docs"),
                               result("https://platform.deepseek.com/", "DeepSeek Platform")],
    "pokemon scarlet nexus mods": [{**result("https://www.youtube.com/watch?v=abcdefghijk", "Best Pokémon mods"),
                                    "thumbnail": "https://images.example/mods.png"},
                                   result("https://www.nexusmods.com/", "Nexus Mods"),
                                   result("https://www.nexusmods.com/pokemonviolet", "Pokémon Violet mods"),
                                   result("https://www.nexusmods.com/pokemonscarlet", "Pokemon Scarlet mods")],
})
TRACK = result("https://open.spotify.com/track/1234567890ABCDEFGHIJKL",
               "Californication - song and lyrics by Red Hot Chili Peppers | Spotify")
ALBUM = result(wp("Californication (album)"), "Californication (album)")
WEB.update({"californication": [ALBUM, TRACK], "californication song": [TRACK, ALBUM],
            "californication album": [ALBUM, TRACK],
            "californication tv series": [result(wp("Californication (TV series)"), "Californication (TV series)")]})
ADOBE = "https://helpx.adobe.com/ca/premiere/desktop/add-video-effects/effects-and-transitions-library/apply-and-customize-chromakey-using-the-ultra-key-effect.html"
PROCEDURE = "green screen key premiere pro"
PROCEDURE_SOURCE = ("In Premiere Pro, add Ultra Key from Video Effects > Keying to the green-screen clip. "
                    "In Effect Controls, use the Key Color eyedropper and sample the background in the Program Monitor.")
AI_EVIDENCE = {
    PROCEDURE: [(ADOBE, "Chromakey in Premiere Pro", PROCEDURE_SOURCE)],
    "deepseek v4 pro 0813 vs glm 5.3": [
        ("https://deepseek.example/v4-pro-0813", "DeepSeek V4 Pro 0813",
         "The fixture reports coding on one benchmark. It gives no API pricing for this snapshot."),
        ("https://glm.example/5-3", "GLM-5.3",
         "The fixture uses a different coding benchmark and provides API pricing."),
    ],
    "jaguar speed": [
        ("https://wildlife.example/jaguar", "Jaguar animal", "The jaguar is a big cat that can sprint over short distances."),
        ("https://cars.example/jaguar", "Jaguar cars", "Top speed varies across Jaguar cars and trims."),
    ],
}
for query, sources in AI_EVIDENCE.items():
    WEB[query] = [{**result(url, title), "content": content} for url, title, content in sources]


class FixtureProvider:
    async def generate(self, system, payload, max_output, on_block, on_visuals=None):
        question = payload["question"]
        sources = {item["url"]: item["id"] for item in payload["evidence"]}
        cited = [sources[url] for url, _, _ in AI_EVIDENCE[question]]
        if question == PROCEDURE:
            blocks = [
                {"kind": "summary", "text": "In *Premiere Pro*, apply **Ultra Key** to the green-screen clip. [S1]", "citations": cited},
                {"kind": "steps", "items": [{"text": "In Effect Controls, use the **Key Color** eyedropper on the green background in the Program Monitor.",
                                             "citations": cited}]},
            ]
        elif question.startswith("deepseek"):
            blocks = [
                {"kind": "summary", "text": "DeepSeek V4 Pro 0813 and GLM-5.3 used different coding benchmarks in these sources.",
                 "citations": cited},
                {"kind": "limitation", "text": "No API pricing was available for the DeepSeek snapshot."},
            ]
        else:
            blocks = [{"kind": "summary", "text": "The jaguar is a short-distance sprinter. The car's top speed depends on the model and trim.",
                       "citations": cited}]
        for block in blocks:
            await asyncio.sleep(0.12)
            on_block(block)
        return {"blocks": blocks}, {"prompt_tokens": 200, "completion_tokens": 80}


async def read_fixture_source(url):
    return next((content for group in AI_EVIDENCE.values() for href, _, content in group if href == url), "")


async def reply(request):
    p = request.url.params
    if request.url.path == "/search":
        print(f"provider {p.get('categories', 'general')} {perf_counter():.3f}", flush=True)
        return httpx.Response(200, json={"results": WEB.get(p.get("q"), [])})
    if request.url.host == "lrclib.net":
        return httpx.Response(200, json=[])
    if request.url.host == "en.wikipedia.org" and p.get("titles") == "Dune (2021 film)":
        print(f"meaning start {perf_counter():.3f}", flush=True)
        await enrichment_delay("dune")
        print(f"meaning done {perf_counter():.3f}", flush=True)
    if request.url.host == "api.open-meteo.com":
        await enrichment_delay("weather in Bengaluru")
        return httpx.Response(503)
    if request.url.host == "geocoding-api.open-meteo.com":
        return httpx.Response(200, json={"results": [{"name": "Bengaluru", "latitude": 13, "longitude": 77.6,
                                                      "population": 8000000}]})
    if request.url.host == "en.wikipedia.org":
        aliases = {"monaco gp": "Super Monaco GP", "andrea kimi antonelli": "Kimi Antonelli",
                   "californication": "Californication (album)",
                   "californication album": "Californication (album)", "californication tv series": "Californication (TV series)",
                   "f1 film": "F1 (film)"}
        for key in ("titles", "gsrsearch"):
            if alias := aliases.get(p.get(key, "").casefold()):
                request = httpx.Request("GET", request.url.copy_set_param(key, alias))
    return (meanings(request) if "dune" in str(request.url).casefold() or p.get("ids") in ("Q1", "Q2")
            else motorsport(request))


@asynccontextmanager
async def lifespan(application):
    async with httpx.AsyncClient(base_url="http://fixture", transport=httpx.MockTransport(reply)) as client:
        application.state.searx = Search(client)
        application.state.ext = client
        await wiki.lookup(client, "Dune")
        await f1.find(client, "Lewis Hamilton")
        yield


async def no_catalog(_client):
    return None


if __name__ == "__main__":
    import tempfile
    from pathlib import Path

    from archer import history
    from archer.ai_service import AIService

    personal = bool(os.environ.get("ARCHER_FIXTURE_PERSONAL"))
    settings.history = personal
    settings.personalize = personal
    settings.semantic_model = "lexical"
    settings.search_provider = "searxng"
    settings.search_fallback = False
    ai_fixture = bool(os.environ.get("ARCHER_AI_FIXTURE"))
    settings.deepseek_api_key = "fixture-only" if ai_fixture else ""
    settings.ai_provider = "deepseek"
    aimodels.ensure = no_catalog
    f1._now = lambda: datetime(2026, 6, 9, tzinfo=timezone.utc)
    with tempfile.TemporaryDirectory() as folder:
        history.DB_PATH = Path(folder) / "history.sqlite3"
        if personal:
            import time
            store = history.History()
            browser_history.store(store, browser_history.Snapshot(pages=[
                ("https://www.youtube.com/watch?v=abcdefghijk", "Best Pokémon mods", "youtube.com", 500, 10, time.time()),
            ]))
            for offset in (7200, 3600):
                at = time.time() - offset
                ident = store.record_search("deepseek", now=at)
                store.record_click(ident, "https://platform.deepseek.com/", "DeepSeek Platform", now=at)
            store.close()
        app.state.ai = AIService(settings, Path(folder))
        if ai_fixture:
            app.state.ai.preferences(True, "classic")
            app.state.ai.provider = FixtureProvider()
            app.state.ai.reader.read = read_fixture_source
        app.router.lifespan_context = lifespan
        uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("ARCHER_FIXTURE_PORT", PORT)),
                    log_level="warning", access_log=False)
