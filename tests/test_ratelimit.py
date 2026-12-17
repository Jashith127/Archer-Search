"""Rate limits: the next free provider answers, later searches skip the limited one, the results page
shows a banner, and everything (strips, AI research) works with DuckDuckGo as the only provider."""

import asyncio
import re
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi.testclient import TestClient

from archer import searxng
from archer.ai_service import AIService
from archer.app import app
from archer.config import Settings, settings
from archer.searxng import Search, SearXNG

from test_ai import FakeProvider, enable, events, prepare

BASE = f"http://{settings.public_host}:{settings.port}"
SUSPENDED = [["brave", "Suspended: too many requests"], ["duckduckgo", "Suspended: access denied"],
             ["google cse", "Suspended: too many requests"], ["startpage", "Suspended: CAPTCHA"]]
DDG_HTML = """<div class="result results_links results_links_deep web-result">
<a rel="nofollow" class="result__a" href="https://example.com/guide">Official guide</a>
<a class="result__snippet" href="https://example.com/guide">A source-backed explanation of the topic.</a>
<div class="clear"></div></div>
<div class="result results_links results_links_deep web-result">
<a rel="nofollow" class="result__a" href="https://example.org/more">Other guide</a>
<a class="result__snippet" href="https://example.org/more">Another source with details.</a>
<div class="clear"></div></div>"""


class Upstream:
    """SearXNG returning a provider-wide 429, and a working DuckDuckGo; counts who was asked."""

    def __init__(self, searxng_down=True, ddg_captcha=False):
        self.searxng_down, self.ddg_captcha, self.calls = searxng_down, ddg_captcha, []

    def __call__(self, request):
        host = request.url.host
        self.calls.append(host)
        if host == "html.duckduckgo.com":
            if self.ddg_captcha:
                return httpx.Response(200, text='<div class="anomaly-modal">Unfortunately, bots use DuckDuckGo too</div>')
            return httpx.Response(200, text=DDG_HTML)
        if host == "duckduckgo.com" and request.url.path == "/":
            return httpx.Response(200, text="vqd='4-123'")
        if host == "duckduckgo.com":
            return httpx.Response(200, json={"results": [{"url": "https://example.com/a", "title": "Guide photo", "image": "https://img.example.com/a.jpg",
                                                          "thumbnail": "https://img.example.com/a_t.jpg", "width": 800, "height": 600}]})
        if request.url.path == "/search":
            if self.searxng_down:
                return httpx.Response(429)
            return httpx.Response(200, json={"results": [{"title": "SearXNG result", "url": "https://example.net/x", "content": "From SearXNG.",
                                                          "engines": ["google"]}], "unresponsive_engines": []})
        return httpx.Response(404)


@pytest.fixture(autouse=True)
def clean_limits(monkeypatch):
    monkeypatch.setattr(settings, "search_fallback", True)  # conftest turns it off for every other suite
    searxng._limits.clear()
    yield
    searxng._limits.clear()


def search(upstream):
    return Search(httpx.AsyncClient(base_url="http://127.0.0.1:8888", transport=httpx.MockTransport(upstream)))


def test_rate_limited_searxng_falls_back_and_is_then_skipped():
    upstream = Upstream()
    s = search(upstream)
    out = asyncio.run(s.search("why do cats knead"))
    assert out.provider == "duckduckgo" and [r.title for r in out.results] == ["Official guide", "Other guide"]
    assert out.notice == "SearXNG is rate-limited, so these results are from DuckDuckGo."
    assert out.limited == [("SearXNG", "SearXNG returned HTTP 429")]
    assert searxng.cooling("searxng") and not searxng.cooling("duckduckgo")
    upstream.calls.clear()
    again = asyncio.run(s.search("another question"))                   # straight to the free provider
    assert again.provider == "duckduckgo" and "127.0.0.1" not in upstream.calls
    assert again.notice == "SearXNG is rate-limited, so these results are from DuckDuckGo."


def test_duckduckgo_captcha_falls_back_to_searxng(monkeypatch):
    monkeypatch.setattr(settings, "search_provider", "duckduckgo")
    out = asyncio.run(search(Upstream(searxng_down=False, ddg_captcha=True)).search("cats"))
    assert out.provider == "searxng" and out.results[0].title == "SearXNG result"
    assert out.notice == "DuckDuckGo is rate-limited, so these results are from SearXNG."
    assert searxng.cooling("duckduckgo")


def test_keys_do_not_join_the_automatic_fallback_chain(monkeypatch):
    assert searxng.fallback_order("searxng") == ["searxng", "duckduckgo"]
    monkeypatch.setattr(settings, "brave_api_key", "k")
    monkeypatch.setattr(settings, "serper_api_key", "k")
    assert searxng.fallback_order("duckduckgo") == ["duckduckgo", "searxng"]


def test_everything_failing_reports_an_error():
    upstream = Upstream(ddg_captcha=True)
    out = asyncio.run(search(upstream).search("cats"))
    assert not out.results and out.error and searxng.cooling("searxng") and searxng.cooling("duckduckgo")


@pytest.fixture
def client(tmp_path):
    upstream = Upstream()
    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        ai = AIService(Settings(_env_file=None, DEEPSEEK_API_KEY="fixture-key"), tmp_path)
        ai.provider = FakeProvider()

        async def read(url):
            return "A source-backed explanation from the public page. " * 10
        ai.reader.read = read
        async with httpx.AsyncClient(base_url="http://127.0.0.1:8888", transport=httpx.MockTransport(upstream)) as http:
            application.state.ai = ai
            application.state.searx = SearXNG(http)
            application.state.ext = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404)))
            yield
        await ai.close()
    app.router.lifespan_context = lifespan
    try:
        with TestClient(app, base_url=BASE) as c:
            yield c
    finally:
        app.router.lifespan_context = original


def test_results_page_shows_the_rate_limit_banner(client):
    html = client.get("/search", params={"q": "why do cats knead"}).text
    banner = re.search(r'<div class="rl-banner".*?</button>\s*</div>', html, re.S)[0]
    assert "SearXNG is rate-limited · Searching with DuckDuckGo for now" in banner and "--rl: #3050ff" in banner
    assert 'data-rl-key="searxng"' in banner and "data-rl-close" in banner and "data-rl-retry" in banner
    # SearXNG's own engines named "brave" and "google" are not the Brave or Google providers, which aren't set up.
    assert not re.search(r"Brave|Google|Startpage", banner)
    assert "Official guide" in html                                                             # DuckDuckGo's results


def test_banner_names_only_limited_providers_that_are_set_up(client, monkeypatch):
    searxng.note_limit("DuckDuckGo", "CAPTCHA", "duckduckgo")
    searxng.note_limit("Brave Search", "HTTP 429", "brave")                 # left over from a key since removed
    html = client.get("/search", params={"q": "why do cats knead"}).text
    banner = re.search(r'<div class="rl-banner".*?</button>\s*</div>', html, re.S)[0]
    assert "SearXNG and DuckDuckGo are rate-limited" in banner and "Brave" not in banner
    monkeypatch.setattr(settings, "brave_api_key", "k")
    html = client.get("/search", params={"q": "why do cats knead"}).text
    assert "Brave Search" in re.search(r'<div class="rl-banner".*?</button>\s*</div>', html, re.S)[0]   # once it has a key, it can be named


def test_strips_and_ai_research_work_on_duckduckgo_alone(client, monkeypatch):
    monkeypatch.setattr(settings, "search_provider", "duckduckgo")
    monkeypatch.setattr(settings, "search_fallback", False)
    assert client.get("/api/strip/images", params={"q": "guide"}).json()[0]["thumb"] == "https://img.example.com/a_t.jpg"
    sid, headers = prepare(client)
    enable(client, headers)
    run = events(client.post("/api/ai/runs", headers=headers, json={"snapshot": sid, "depth": "research"}))
    assert run[-1]["event"] == "complete" and any(e["event"] == "block" for e in run)
    sources = next(e["data"]["sources"] for e in run if e["event"] == "sources")
    assert any(s["url"] == "https://example.com/guide" for s in sources)


def test_engine_variants_share_one_banner_entry():
    for engine in ("brave", "brave.images", "google cse", "google news", "startpage images"):
        searxng.note_limit(engine, "Suspended: too many requests")
    assert sorted(e["engine"] for e in searxng.active_limits()) == ["brave", "google", "startpage"]


def test_only_real_rate_limits_count():
    for reason in ("Suspended: too many requests", "Suspended: CAPTCHA", "HTTP error 429", "Google's daily query limit is used up",
                   "Brave's rate limit or monthly credit is used up", "Quota exceeded"):
        assert searxng.RATE_LIMITED.search(reason), reason
    for reason in ("timeout", "result limit reached for this page", "SearXNG returned HTTP 500"):
        assert not searxng.RATE_LIMITED.search(reason), reason


def test_case_and_spacing_variants_share_one_searxng_call():
    upstream = Upstream(searxng_down=False)
    s = search(upstream)

    async def run():
        await s.search("dune", "news")
        await s.search("  Dune ", "news")   # the entity panel's top story asks with the article's title
        await s.search("DUNE", "news")
    asyncio.run(run())
    assert upstream.calls.count("127.0.0.1") == 1


def test_searxng_requests_turn_wikidata_off():
    seen = []

    def upstream(request):
        seen.append(request.url.params)
        return httpx.Response(200, json={"results": [], "unresponsive_engines": []})
    asyncio.run(search(upstream).search("dune"))
    assert seen[0]["disabled_engines"] == "wikidata__general"
    assert seen[0]["categories"] == "general"


def test_only_real_rate_limits_count():
    for reason in ("Suspended: too many requests", "Suspended: CAPTCHA", "HTTP error 429", "Google's daily query limit is used up",
                   "Brave's rate limit or monthly credit is used up", "Quota exceeded"):
        assert searxng.RATE_LIMITED.search(reason), reason
    for reason in ("timeout", "result limit reached for this page", "SearXNG returned HTTP 500"):
        assert not searxng.RATE_LIMITED.search(reason), reason


def test_case_and_spacing_variants_share_one_searxng_call():
    upstream = Upstream(searxng_down=False)
    s = search(upstream)

    async def run():
        await s.search("dune", "news")
        await s.search("  Dune ", "news")   # the entity panel's top story asks with the article's title
        await s.search("DUNE", "news")
    asyncio.run(run())
    assert upstream.calls.count("127.0.0.1") == 1


def test_a_working_nothing_found_is_cached_but_a_rate_limit_is_not(monkeypatch):
    calls = []

    def empty(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={"results": [], "unresponsive_engines": []})
    s = search(empty)
    asyncio.run(s.search("zzqx nothing", "news"))
    asyncio.run(s.search("zzqx nothing", "news"))
    assert calls == ["/search", "/"]  # primary and free fallback, then the short empty-result cache

    monkeypatch.setattr(settings, "search_fallback", False)
    limited = Upstream(searxng_down=True)
    s = search(limited)
    asyncio.run(s.search("anything"))
    asyncio.run(s.search("anything"))
    assert limited.calls.count("127.0.0.1") == 1  # cooldown, not a cached search result
    for entry in searxng._limits.values():
        entry["until"] = 0
    limited.searxng_down = False
    assert asyncio.run(s.search("anything")).results


def test_retry_after_overrides_the_default_cooldown(monkeypatch):
    monkeypatch.setattr(settings, "search_fallback", False)
    clock = [1000]
    monkeypatch.setattr(searxng.time, "time", lambda: clock[0])
    calls = []

    def upstream(request):
        calls.append(request.url.path)
        return httpx.Response(429, headers={"Retry-After": "2"})

    engine = search(upstream)
    asyncio.run(engine.search("first"))
    clock[0] += 1
    asyncio.run(engine.search("second"))
    clock[0] += 1
    asyncio.run(engine.search("third"))
    assert calls == ["/search", "/search"]


@pytest.mark.parametrize("failures", [SUSPENDED, [SUSPENDED[0], ["google", "timeout"]]])
def test_engine_failures_do_not_disable_other_searches(failures):
    upstream = Upstream(searxng_down=False)

    def reply(request):
        if request.url.params.get("q") == "first" and request.url.path == "/search":
            return httpx.Response(200, json={"results": [], "unresponsive_engines": failures})
        return upstream(request)

    service = search(reply)
    fallback = asyncio.run(service.search("first"))
    assert fallback.provider == "duckduckgo" and len(fallback.results) == 2
    assert "some engines were unavailable" in fallback.notice
    assert tuple(SUSPENDED[0]) in fallback.limited
    assert not searxng.cooling("searxng")
    assert asyncio.run(service.search("second")).results[0].title == "SearXNG result"


def test_failed_images_cannot_block_web_or_cache_failure(monkeypatch):
    monkeypatch.setattr(settings, "search_fallback", False)
    upstream = Upstream(searxng_down=False)
    calls = []

    def reply(request):
        calls.append(request.url.params["categories"])
        if len(calls) == 1:
            return httpx.Response(200, json={"results": [], "unresponsive_engines": [["brave.images", "CAPTCHA"]]})
        return upstream(request)

    service = search(reply)
    assert "unavailable" in asyncio.run(service.search("cats", "images")).error
    assert asyncio.run(service.search("cats")).results
    assert asyncio.run(service.search("cats", "images")).results
    assert calls == ["images", "general", "images"]


def test_banner_expiry_follows_retry_after(monkeypatch):
    monkeypatch.setattr(searxng.time, "time", lambda: 1000)
    searxng.note_limit("SearXNG", "429", "searxng", "2")
    searxng.note_limit("DuckDuckGo", "429", "duckduckgo", "7200")
    monkeypatch.setattr(searxng.time, "time", lambda: 1002)
    assert [e["provider"] for e in searxng.active_limits()] == ["duckduckgo"]
    monkeypatch.setattr(searxng.time, "time", lambda: 5000)
    assert searxng.active_limits() and searxng.cooling("duckduckgo")
    assert not searxng.RATE_LIMITED.search("Suspended: timeout")
