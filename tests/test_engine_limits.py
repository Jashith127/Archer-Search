"""Spending fewer of the upstream engines' rate limits, and recovering sooner when one hits."""
import yaml
from fastapi.testclient import TestClient

from archer import companion, searxng, searxng_local
from archer.app import app

from test_app import BASE
from test_history import SAME, csrf


def test_new_settings_bench_engines_for_minutes_not_days():
    times = yaml.safe_load(searxng_local.default_settings())["search"]["suspended_times"]
    assert max(times.values()) <= 1800
    assert {"SearxEngineCaptcha", "cf_SearxEngineCaptcha", "recaptcha_SearxEngineCaptcha"} <= set(times)


def test_existing_archer_settings_gain_them_once_and_others_are_left_alone():
    old = ("# SearXNG for Archer, created by Archer.\nuse_default_settings: true\nserver:\n  limiter: false\n"
           "search:\n  autocomplete: \"duckduckgo\"\n  formats:\n    - html\n    - json\n")
    new = searxng_local.with_suspensions(old)
    data = yaml.safe_load(new)
    assert data["search"]["suspended_times"]["SearxEngineCaptcha"] == 600
    assert data["search"]["formats"] == ["html", "json"] and data["server"] == {"limiter": False}
    assert searxng_local.with_suspensions(new) == new
    mine = "use_default_settings: true\nsearch:\n  formats: [json]\n"  # someone's own file
    assert searxng_local.with_suspensions(mine) == mine
    tuned = old.replace("search:\n", "search:\n  suspended_times:\n    SearxEngineCaptcha: 60\n")
    assert searxng_local.with_suspensions(tuned) == tuned


def test_try_again_clears_cooldowns_and_restarts_a_managed_searxng(monkeypatch):
    calls = []
    monkeypatch.setattr(companion, "searxng_managed", lambda: True)
    monkeypatch.setattr(companion, "searxng_running", lambda: True)
    monkeypatch.setattr(companion, "searxng_stop", lambda: calls.append("stop"))
    monkeypatch.setattr(companion, "searxng_start", lambda: calls.append("start") or True)
    searxng.note_limit("searxng", "Suspended: too many requests", "searxng")
    assert searxng.cooling("searxng")
    with TestClient(app, base_url=BASE) as client:
        assert client.post("/api/app/engines/reset", headers=SAME).status_code == 403  # no CSRF token
        assert calls == [] and searxng.cooling("searxng")
        got = client.post("/api/app/engines/reset", headers={**SAME, "X-Archer-CSRF": csrf(client)}).json()
    assert got == {"reset": True, "restarted": True}
    assert calls == ["stop", "start"] and not searxng.cooling("searxng")


def test_try_again_with_an_outside_searxng_only_clears_cooldowns(monkeypatch):
    monkeypatch.setattr(companion, "searxng_managed", lambda: False)
    searxng.note_limit("duckduckgo", "CAPTCHA", "duckduckgo")
    with TestClient(app, base_url=BASE) as client:
        got = client.post("/api/app/engines/reset", headers={**SAME, "X-Archer-CSRF": csrf(client)}).json()
    assert got == {"reset": True, "restarted": False} and not searxng.cooling("duckduckgo")
