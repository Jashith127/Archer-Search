"""Tidbits: every card belongs to one, the setting round-trips, and a switched-off card is never shown."""
import asyncio
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from archer import tidbits, views
from archer.app import app
from archer.config import Settings, settings
from archer.searxng import SearchResponse, SearXNG
from archer.settings_service import SettingsService
from archer.sources import wiki

BASE = f"http://{settings.public_host}:{settings.port}"
HEROES = Path(views.__file__).parent / "templates" / "heroes"
# Templates picked by an entity panel's kind (search_hero.html), covered through BY_ENTITY.
ENTITY_TEMPLATES = {"entity", "f1", "race", "circuit", "car", "club", "league", "valorant", "esports", "game"}


def test_every_card_belongs_to_a_tidbit():
    stems = {p.stem for p in HEROES.glob("*.html")}
    assert stems - ENTITY_TEMPLATES - set(tidbits.BY_HERO) == set()
    kinds = set(wiki.KINDS) | {"thing", "esplayer"}
    assert kinds - set(tidbits.BY_ENTITY) == set()
    assert len(set(tidbits.KEYS)) == len(tidbits.KEYS)


def test_key_for_and_enabled():
    assert tidbits.key_for("entity", {"kind": "film"}) == "film"
    assert tidbits.key_for("entity", {"kind": "something-new"}) == "topics"
    assert tidbits.key_for("solve") == "calculator"
    assert not tidbits.enabled("calculator,film", "entity", {"kind": "tv"})
    assert tidbits.enabled("calculator,film", "weather")
    assert tidbits.normalize(" Film,nope,calculator,film") == "calculator,film"


def test_setting_is_saved_in_registry_order(tmp_path):
    path = tmp_path / ".env"
    path.write_text("", encoding="utf-8")
    service = SettingsService(path, live=Settings(_env_file=path))
    result = service.apply({"tidbits_off": "film,unknown,calculator"})
    assert result["changed"] == ["tidbits_off"]
    assert service.live.tidbits_off == "calculator,film"


class FakeSearch:
    def __init__(self, response):
        self.response = response

    async def search(self, *args, **kwargs):
        return self.response


def _build(q, response=None):
    async def main():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500))) as ext:
            return await views.build(FakeSearch(response or SearchResponse()), ext, q, "all", 1)
    return asyncio.run(main())


def test_local_card_follows_its_switch(monkeypatch):
    monkeypatch.setattr(settings, "tidbits_off", "")
    assert _build("2+2*3").hero.kind == "calc"
    monkeypatch.setattr(settings, "tidbits_off", "calculator")
    assert _build("2+2*3").hero is None


def test_switched_off_lookup_is_never_made(monkeypatch):
    monkeypatch.setattr(settings, "tidbits_off", "weather")
    called = []

    async def builder(ext, query):
        called.append(query.text)
        return views.Hero("weather", {})

    monkeypatch.setitem(views.ASYNC_HEROES, "weather", builder)
    assert _build("weather in chennai").hero is None and called == []


def test_hidden_panel_leaves_room_for_a_quick_answer(monkeypatch):
    answer = {"engine": "duckduckgo", "answer": "A long enough instant answer about the film, from DuckDuckGo.",
              "url": "https://example.com/dune"}
    response = SearchResponse(answers=[answer])
    view = views.View(q="dune", tab="all", page=1, query=views.classify("dune", "inr"))
    view.hero = views.Hero("entity", {"kind": "film", "title": "Dune"})
    monkeypatch.setattr(settings, "tidbits_off", "film")
    views._drop_hidden(view, view.query, response)
    assert view.hero.kind == "answer"
    view.hero = views.Hero("entity", {"kind": "film", "title": "Dune"})
    monkeypatch.setattr(settings, "tidbits_off", "film,answer")
    views._drop_hidden(view, view.query, response)
    assert view.hero is None


@pytest.fixture
def client(tmp_path):
    path = tmp_path / ".env"
    path.write_text("ARCHER_TIDBITS_OFF=film\n", encoding="utf-8")
    with TestClient(app, base_url=BASE) as c:
        app.state.settings_service = SettingsService(path, live=Settings(_env_file=path))
        app.state.searx = SearXNG(httpx.AsyncClient(base_url="http://fixture", transport=httpx.MockTransport(lambda r: httpx.Response(404))))
        yield c
    del app.state.settings_service


def test_companion_has_a_tidbits_pane(client):
    html = client.get("/app").text
    assert 'data-pane="tidbits"' in html and 'href="#tidbits"' in html
    assert html.count('class="c-row c-row--switch c-tidbit"') == len(tidbits.TIDBITS)
    assert 'id="t-film" value="film" data-input>' in html  # off: no "checked"
    assert 'id="t-books" value="books" data-input checked' in html
    assert f"{len(tidbits.TIDBITS) - 1} of {len(tidbits.TIDBITS)}" in html
