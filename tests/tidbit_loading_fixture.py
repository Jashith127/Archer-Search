"""Capture server-generated document and detached NDJSON for the Chromium tidbit regression.

Run from the repository: python tests/tidbit_loading_fixture.py
"""
import asyncio
import json
import re
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

import screen_browser_server as fx
from archer import history
from archer.ai_service import AIService
from archer.app import app
from archer.config import settings
from archer.searxng import SearXNG
from archer.sources import wiki
from test_heroes import BASE


def amount(number, unit):
    return {"mainsnak": {"snaktype": "value", "datavalue": {"type": "quantity", "value": {
        "amount": f"+{number}", "unit": f"http://www.wikidata.org/entity/{unit}"}}}, "rank": "normal"}


async def reply(request):
    if request.url.host == "www.wikidata.org" and request.url.params.get("props") == "labels":
        await asyncio.sleep(0.4)
    elif request.url.host in ("en.wikipedia.org", "www.wikidata.org"):
        await asyncio.sleep(0.08)
    return fx.reply(request)


def main():
    fx.ART = "https://fixture.test/fixture-art/"
    fx.FILM_CLAIMS.update({"P577": [fx.when("+2021-09-03T00:00:00Z")], "P2047": [amount(155, "Q7727")],
                           "P136": [fx.claim("Q80001"), fx.claim("Q80002")], "P6466": [fx.claim("fixture-dune")],
                           "P2142": [amount(401800000, "Q4917")], "P2130": [amount(165000000, "Q4917")],
                           "P495": [fx.claim("Q30")]})
    fx.FILM_CLAIMS.pop("P1874", None)
    fx.FILM_CLAIMS.pop("P8055", None)
    fx.PEOPLE.update({"Q80001": "science fiction film", "Q80002": "action film", "Q30": "United States", "Q7727": "minute"})
    settings.history = settings.personalize = False
    settings.search_provider = "searxng"
    settings.search_fallback = False
    settings.tmdb_api_key = ""
    output = Path("screenshots/tidbit-loading-check")
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        directory = Path(folder)
        wiki.PANEL_CACHE = directory / "panels.sqlite3"
        history.DB_PATH = directory / "history.sqlite3"

        @asynccontextmanager
        async def lifespan(application):
            async with httpx.AsyncClient(base_url="http://fixture", transport=httpx.MockTransport(reply)) as client:
                application.state.searx = SearXNG(client)
                application.state.ext = client
                application.state.ai = AIService(settings, directory)
                application.state.history = history.History()
                yield
                application.state.history.close()

        app.router.lifespan_context = lifespan
        with TestClient(app, base_url=BASE) as client:
            for name in ("dune", "skins", "zendaya"):
                document = client.get("/search", params={"q": name}).text
                key = re.search(r'data-tidbit-run="([^"]+)"', document).group(1)
                assert document.endswith("</html>\n")
                assert 'data-late="hero"' not in document
                events = [json.loads(line) for line in client.get("/api/tidbit/" + key).text.splitlines()]
                assert events[0]["event"] == "partial" and events[-1]["event"] == "complete", events
                if name == "dune":
                    assert "2h 35m" in events[0]["html"] and 'data-tidbit-ready="fact:Director"' not in events[0]["html"], events[0]["html"]
                    assert "Denis Villeneuve" in events[-1]["html"] and "Hulu" in events[0]["html"]
                (output / f"{name}.json").write_text(json.dumps({"document": document, "events": events}), encoding="utf-8")
                print(name, [event["event"] for event in events], flush=True)


if __name__ == "__main__":
    main()
