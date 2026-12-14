"""The companion's SearXNG monitor: state, actions, engine switches and a log without searches."""
import asyncio

import httpx
import pytest

from archer import searxng, searxng_control
from archer.config import settings


@pytest.fixture
def external(monkeypatch):
    monkeypatch.setattr(settings, "searxng_runtime", "external")
    monkeypatch.setattr(settings, "searxng_url", "http://sx.test")
    monkeypatch.setattr(settings, "searxng_engines_off", "bing images__images")
    searxng.reset_limits()
    searxng_control._engines.clear()
    yield
    searxng.reset_limits()


def call(handler, what):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await what(client)
    return asyncio.run(run())


def test_snapshot_reports_running_resting_and_unreachable(external):
    ok = lambda request: httpx.Response(200, text="OK")
    data = call(ok, searxng_control.snapshot)
    assert data["state"] == "running" and data["latency"] >= 1 and data["controls"] is False
    searxng.note_limit("brave", "too many requests")
    assert call(ok, searxng_control.snapshot)["state"] == "resting"
    assert call(lambda request: httpx.Response(500), searxng_control.snapshot)["state"] == "unreachable"


def test_engines_are_grouped_and_marked(external):
    listed = {"engines": [
        {"name": "bing images", "categories": ["images"], "enabled": True},
        {"name": "brave", "categories": ["general", "web"], "enabled": True},
        {"name": "off by default", "categories": ["general"], "enabled": False},
        {"name": "wikidata", "categories": ["general"], "enabled": True}]}
    searxng.note_limit("brave", "captcha")
    data = call(lambda request: httpx.Response(200, json=listed), searxng_control.engines)
    assert data["groups"] == [
        {"category": "general", "engines": [{"name": "brave", "token": "brave__general", "on": True, "resting": True}]},
        {"category": "images", "engines": [{"name": "bing images", "token": "bing images__images", "on": False, "resting": False}]}]


def test_an_external_instance_is_not_started_or_stopped(external):
    with pytest.raises(searxng_control.ControlError):
        asyncio.run(searxng_control.act("stop"))


def test_the_log_is_shown_without_searches():
    line = searxng_control.redact("GET https://example.com/s?q=my+secret data={'q': 'my secret'} q=secret")
    assert "secret" not in line and "example.com/s" in line
