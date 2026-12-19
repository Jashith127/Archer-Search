"""Speed work: shared warm-ups, one panel build per Wikidata item, meaning checks that start early,
SearXNG's start (trimmed engines, searches that wait for it), the banner letting a recovered
provider go, and a results page Back can restore. All mocked."""

import asyncio

import httpx
import pytest

from archer import searxng, searxng_local, warm
from archer.config import settings
from archer.searxng import Search
from archer.sources import wiki

import test_meanings
from tidbit_test_helper import loaded_search
from test_meanings import client, upstream  # noqa: F401 - the fixture, and its Wikimedia stand-in


# ------------------------------------------------------------------ warm

def test_shared_runs_once_for_concurrent_askers_and_keeps_the_answer():
    calls = []

    async def fetch():
        calls.append(1)
        await asyncio.sleep(0.01)
        return {"cast": ["A"]}

    async def main():
        warm.start(("t", "x"), fetch)                        # the server's warm-up
        a, b = await asyncio.gather(warm.shared(("t", "x"), fetch), warm.shared(("t", "x"), fetch))
        c = await warm.shared(("t", "x"), fetch)              # finished, still joinable for a minute
        return a, b, c

    a, b, c = asyncio.run(main())
    assert a == b == c == {"cast": ["A"]} and len(calls) == 1


def test_a_failed_warm_up_is_not_served_again():
    calls = []

    async def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError("down")
        return "ok"

    async def main():
        task = warm.start(("t", "flaky"), flaky)
        with pytest.raises(httpx.ConnectError):
            await task
        await asyncio.sleep(0)
        return await warm.shared(("t", "flaky"), flaky)

    assert asyncio.run(main()) == "ok" and len(calls) == 2


# --------------------------------------------------------- panels and meanings

def test_two_names_for_one_item_build_its_panel_once():
    """"archer" redirects to Archery, "Archery" is its title: one item, so one claims request."""
    wiki._entity_cache._data.clear()
    asked = []

    def counting(request):
        if request.url.params.get("ids") == "Q3" and request.url.params.get("props", "").startswith("claims"):
            asked.append(request.url.params["ids"])
        return upstream(request)

    async def main():
        ext = httpx.AsyncClient(transport=httpx.MockTransport(counting))
        return await asyncio.gather(wiki.lookup(ext, "archer"), wiki.lookup(ext, "Archery"))

    one, two = asyncio.run(main())
    assert one["title"] == two["title"] == "Archery" and asked == ["Q3"]
    assert wiki._entity_cache.get("archery")  # and the article's own title answers from the cache


def test_brand_site_check_is_asked_once_though_it_starts_early(client, monkeypatch):  # noqa: F811
    asked = []

    def counting(request):
        if request.url.params.get("list") == "search":
            asked.append(request.url.params["srsearch"])
        return upstream(request)

    from archer.app import app
    app.state.ext = httpx.AsyncClient(transport=httpx.MockTransport(counting))
    html = loaded_search(client, params={"q": "apple"}).text
    assert test_meanings.hero_title(html) == "Apple Inc." and len(asked) == 1


# ------------------------------------------------------------- results page

def test_results_page_can_be_restored_by_back_and_preloads_its_strips(client, monkeypatch):  # noqa: F811
    monkeypatch.setitem(test_meanings.WEB, "dune news", test_meanings.WEB["dune"])
    resp = client.get("/search", params={"q": "dune news"})
    assert resp.headers["cache-control"] == "private, no-cache"
    assert 'rel="preload" as="fetch" crossorigin="anonymous" href="/api/strip/news?q=dune%20news"' in resp.text


def test_the_placeholder_says_searxng_is_starting(client, monkeypatch):  # noqa: F811
    from archer import app as app_module
    monkeypatch.setattr(app_module, "local_starting", lambda: True)
    monkeypatch.setattr(searxng, "START_WAIT", 0)
    assert "Starting SearXNG" in client.get("/search", params={"q": "dune"}).text


# ------------------------------------------------------------- SearXNG start

ENGINES_YML = """general:
  debug: false
engines:
  - name: wikipedia
    engine: wikipedia
  - name: startpage
    engine: startpage
    inactive: true  # uses a Proof Of Work captcha
  - name: bing
    engine: bing
    disabled: true
  - name: brave.images
    engine: brave
  - name: ahmia
    engine: ahmia
doi_resolvers:
  oadoi.org: 'https://oadoi.org/'
"""


def test_only_the_engines_searxng_enables_are_loaded(tmp_path):
    (tmp_path / "searx").mkdir()
    (tmp_path / "searx" / "settings.yml").write_text(ENGINES_YML, encoding="utf-8")
    engines = searxng_local.default_engines(tmp_path)
    assert engines == ["wikipedia", "brave.images"]

    trimmed = searxng_local.trim_engines(searxng_local.default_settings(), engines)
    assert "use_default_settings: true" not in trimmed and '      - "brave.images"\n' in trimmed
    assert "server:\n" in trimmed and "  formats:\n" in trimmed  # the rest of the file stays
    assert searxng_local.trim_engines(trimmed, engines) == trimmed
    again = searxng_local.trim_engines(trimmed, ["wikipedia"])  # a newer release: the block is redone
    assert '"brave.images"' not in again and "server:\n" in again

    custom = "use_default_settings:\n  engines:\n    remove:\n      - google\n"
    assert searxng_local.trim_engines(custom, engines) == custom  # someone's own setup is theirs


def _search(handler):
    return Search(httpx.AsyncClient(base_url=settings.searxng_url, transport=httpx.MockTransport(handler)), probe_local=True)


def test_a_search_waits_for_the_searxng_archer_is_starting(monkeypatch):
    starting = iter([True, True, True])
    monkeypatch.setattr(searxng, "local_starting", lambda: next(starting, False))
    monkeypatch.setattr(searxng, "_local_down", lambda: False)
    got = asyncio.run(_search(lambda r: httpx.Response(200, json={"results": [
        {"url": "https://example.com/", "title": "Example", "content": "x"}]})).search("dune"))
    assert [r.url for r in got.results] == ["https://example.com/"]


def test_a_search_gives_up_on_a_start_that_takes_too_long(monkeypatch):
    monkeypatch.setattr(searxng, "local_starting", lambda: True)
    monkeypatch.setattr(searxng, "START_WAIT", 0)
    got = asyncio.run(_search(lambda r: pytest.fail("asked a SearXNG that isn't up")).search("dune"))
    assert got.error == "SearXNG is still starting"


def test_suggestions_skip_a_starting_searxng(monkeypatch):
    monkeypatch.setattr(searxng, "local_starting", lambda: True)
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        return httpx.Response(200, json=["dune", ["dune part two"]])

    asyncio.run(_search(handler).autocomplete("dune"))
    assert "127.0.0.1" not in hosts and hosts


# --------------------------------------------------------- rate-limit banner

def test_a_provider_that_answers_again_leaves_the_banner(monkeypatch):
    searxng._limits.clear()
    searxng.note_limit("SearXNG", "every engine is rate-limited", "searxng")
    for entry in searxng._limits.values():
        entry["until"] = 0
    monkeypatch.setattr(searxng, "_local_down", lambda: False)
    asyncio.run(_search(lambda r: httpx.Response(200, json={"results": [
        {"url": "https://example.com/", "title": "Example", "content": "x"}]})).search("dune"))
    assert not searxng.active_limits() and not searxng.cooling("searxng")


# ----------------------------------------------------------------- odds and ends

@pytest.mark.parametrize("amount,unit,shown", [("10809", "Q11574", "3h 0m"), ("215", "Q11574", "3:35"),
                                               ("166", "Q7727", "2h 46m"), ("2.5", "Q25235", "2h 30m")])
def test_runtimes_read_the_same_whatever_unit_wikidata_used(amount, unit, shown):
    assert wiki._fmt_amount({"amount": amount, "unit": "http://www.wikidata.org/entity/" + unit}, {}) == shown


def test_lazy_rows_only_start_for_the_settled_meaning(client):  # noqa: F811
    from archer import views
    from archer.app import app
    seen = []

    async def main():
        return await views.build(app.state.searx, app.state.ext, "dune", "all", 1,
                                 on_hero=lambda view: seen.append(view.hero.data["title"]))

    wiki._entity_cache._data.clear()
    view = asyncio.run(main())
    # The lookup of "dune" answered first (the landform); the web's film still wins the panel.
    assert seen == ["Dune (2021 film)"] and view.hero.data["title"] == "Dune (2021 film)"


@pytest.mark.parametrize("phase", ["meaning", "dedicated", "failure"])
def test_search_stream_has_a_link_while_enrichment_is_blocked(client, monkeypatch, phase):
    from starlette.requests import Request
    from archer import views
    from archer.app import _search_page, api_tidbit, app

    async def main():
        entered, release = asyncio.Event(), asyncio.Event()
        original = views._settle_meaning

        async def meaning(*args):
            assert args[2].data["title"] == "Dune"  # the first candidate is already available
            entered.set()
            await release.wait()
            return await original(*args)

        async def dedicated(*args):
            entered.set()
            await release.wait()
            if phase == "failure":
                raise httpx.ConnectError("forecast unavailable")
            return None

        q = "dune" if phase == "meaning" else "weather in Bengaluru"
        monkeypatch.setitem(test_meanings.WEB, q, test_meanings.WEB["dune"])
        if phase == "meaning":
            monkeypatch.setattr(views, "_settle_meaning", meaning)
        else:
            monkeypatch.setitem(views.ASYNC_HEROES, "weather", dedicated)
        await wiki.lookup(app.state.ext, "Dune")
        ai = app.state.ai
        session = ai.session(None)
        request = Request({"type": "http", "app": app, "headers": [(b"cookie", ("archer_session=" + session.id).encode())]})
        stream = _search_page(request, q, "all", 1, False, "", ai, session)
        try:
            assert "serp-wait" in await anext(stream)
            body = await asyncio.wait_for(anext(stream), timeout=1)
            assert entered.is_set() and not release.is_set()
            assert '<h3 class="result-title"><a href="https://en.wikipedia.org/wiki/Dune_' in body
            assert 'class="hero-title"' not in body
            assert "</html>" in await asyncio.wait_for(anext(stream), timeout=1)
            assert not release.is_set()
            import json, re
            key = re.search(r'data-tidbit-run="([^"]+)"', body).group(1)
            response = await api_tidbit(request, key)
            release.set()
            events = [json.loads(chunk) async for chunk in response.body_iterator]
            late = next(event["html"] for event in events if event["event"] == "complete")
            assert 'data-late="hero"' in late
            if phase == "failure":
                assert "Open-Meteo" in late
        finally:
            release.set()
            await stream.aclose()

    asyncio.run(main())


def test_calculator_precedes_provider_and_is_not_repeated(client):
    from starlette.requests import Request
    from archer.app import _search_page, app

    async def main():
        request = Request({"type": "http", "app": app, "headers": []})
        ai = app.state.ai
        stream = _search_page(request, "15 * 19", "all", 1, False, "", ai, ai.session(None))
        first = await anext(stream)
        assert 'class="calc-value">285<' in first
        assert "calc-value" not in "".join([chunk async for chunk in stream])

    asyncio.run(main())
