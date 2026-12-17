import asyncio

import httpx
import pytest

from archer import brave_budget as budget, searxng
from archer.config import settings
from archer.settings_service import check_connection, SettingsService
from test_ratelimit import DDG_HTML


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    searxng.reset_limits()
    monkeypatch.setattr(settings, "brave_api_key", "fixture")
    monkeypatch.setattr(settings, "brave_fallback", "last")
    monkeypatch.setattr(settings, "search_fallback", True)
    monkeypatch.setattr(settings, "brave_monthly_usd", 5)
    yield
    searxng.reset_limits()


@pytest.mark.parametrize("order,success,expected", [
    ("last", "sx", ["sx"]),
    ("last", "ddg", ["sx", "ddg"]),
    ("last", "api", ["sx", "ddg", "api"]),
    ("second", "api", ["sx", "api"]),
    ("second", "ddg", ["sx", "api", "ddg"]),
])
def test_priority(monkeypatch, order, success, expected):
    monkeypatch.setattr(settings, "brave_fallback", order)
    calls = []

    def reply(req):
        name = {"html.duckduckgo.com": "ddg", "api.search.brave.com": "api"}.get(req.url.host, "sx")
        calls.append(name)
        if name != success:
            return httpx.Response(503)
        if name == "ddg":
            return httpx.Response(200, text=DDG_HTML)
        results = {"results": [{"url": "https://example.org", "title": "hit"}]}
        return httpx.Response(200, json={"web": results} if name == "api" else results)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
            search = searxng.Search(http)
            assert (await search.search("one")).results
            assert (await search.search("one")).results
    asyncio.run(run())
    assert calls == expected
    assert budget.snapshot()["calls"] == expected.count("api")


def test_limit_across_concurrent_requests_and_tests(monkeypatch):
    monkeypatch.setattr(settings, "brave_monthly_usd", 0.01)
    calls = []

    def reply(req):
        calls.append(req.url.host)
        return httpx.Response(200, json={"web": {"results": []}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
            await asyncio.gather(*(check_connection(http, "brave") for _ in range(9)))
            monkeypatch.setattr(settings, "search_provider", "brave")
            monkeypatch.setattr(settings, "search_fallback", False)
            assert "spending limit" in (await searxng.Search(http).search("one")).error
    asyncio.run(run())
    assert len(calls) == 2
    assert budget.snapshot()["remaining"] == 0


@pytest.mark.parametrize("code,limit,allowed", [(402, 0, False), (200, 0, True), (200, 1000, False)])
def test_quota_and_payment_response(code, limit, allowed):
    calls = []

    def reply(req):
        calls.append(req.url.host)
        return httpx.Response(code, headers={"X-RateLimit-Limit": f"50, {limit}", "X-RateLimit-Remaining": "49, 0"})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
            await check_connection(http, "brave")
            assert (await check_connection(http, "brave"))["ok"] is allowed
    asyncio.run(run())
    assert len(calls) == 1 + allowed


def test_month_rollover(monkeypatch, tmp_path):
    monkeypatch.setattr(budget, "month", lambda: "2026-12")
    service = SettingsService(tmp_path / ".env", live=settings.model_copy())
    service.apply({"brave_prior_calls": "999", "brave_monthly_usd": "5"})
    monkeypatch.setattr(budget, "settings", service.live)
    assert budget.snapshot()["remaining"] == 1
    budget._usage(reserve=True)
    assert budget.snapshot()["remaining"] == 0
    monkeypatch.setattr(budget, "month", lambda: "2027-01")
    assert budget.snapshot()["remaining"] == 1000


def test_no_paid_fallback_for_background_or_media():
    def reply(req):
        assert req.url.host != "api.search.brave.com"
        return httpx.Response(503)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
            search = searxng.Search(http)
            await searxng.research_search(search, "ai")
            await searxng.background_search(search, "music")
            await search.search("photos", "images")
    asyncio.run(run())
    assert budget.snapshot()["calls"] == 0


def test_admin_monthly_usage(monkeypatch):
    key = "bsk_admin_live_fake_test"
    monkeypatch.setattr(settings, "brave_admin_key", key)
    budget._usage(reserve=True)
    calls = []

    def reply(req):
        assert req.url.path == "/admin/v1/usage"
        assert req.headers["authorization"] == "Bearer " + key
        assert "X-Subscription-Token" not in req.headers
        assert req.url.params["bucket_width"] == "1mo"
        calls.append(req.url.params.get("page"))
        return httpx.Response(200, json={
            "data": [{"starting_at": budget.month() + "-01T00:00:00Z",
                      "results": [{"plan_id": "p", "requests": 990}, {"plan_id": "a", "requests": 91}]}],
            "plans": {"p": {"name": "Search"}, "a": {"name": "Autosuggest"}}, "has_more": False})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
            assert (await check_connection(http, "brave_admin"))["ok"]
            assert budget.snapshot()["remaining"] == 10
            budget._usage(reserve=True)
            assert (await check_connection(http, "brave_admin"))["ok"]
            assert budget.snapshot()["remaining"] == 9
            assert key not in str(budget.snapshot())
    asyncio.run(run())


def test_helium_volume():
    import sqlite3
    from datetime import datetime, timezone
    from archer.search_volume import count
    from archer.browser_history import CHROMIUM_EPOCH
    db = sqlite3.connect(":memory:")
    db.executescript("CREATE TABLE visits(url,visit_time,transition); CREATE TABLE urls(id,url);")
    now = datetime(2026, 12, 17, tzinfo=timezone.utc)
    urls = ["https://www.google.com/search?q=private", "https://archer.localhost/search?q=private",
            "https://youtube.com/results?search_query=music", "https://duckduckgo.com/?q=another"]
    for i,url in enumerate(urls):
        db.execute("INSERT INTO urls VALUES (?,?)", (i,url))
        db.execute("INSERT INTO visits VALUES (?,?,1)", (i,(now.timestamp()+CHROMIUM_EPOCH-100+i)*1000000))
    data = count(db, now)
    db.close()
    assert data["rolling"] == 2 and data["monthly"] == {"2026-12": 2}
    assert "private" not in str(data)
