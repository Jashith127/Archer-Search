"""Home shortcuts and Start page settings: validation, local persistence and the guarded API."""
import base64
import re
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import archer.app as archer_app
from archer import ai_routes, home_settings, marks, shortcuts
from archer.app import app
from archer.config import settings

BASE = f"http://{settings.public_host}:{settings.port}"


# ---------------------------------------------------------------- shortcuts

def test_shortcut_address_is_normalised_and_validated():
    assert shortcuts.Shortcut(url="example.com/path").url == "https://example.com/path"
    assert shortcuts.Shortcut(url="https://example.com/a?b=1#c").url == "https://example.com/a?b=1#c"
    for bad in ("", "   ", "javascript:alert(1)", "ftp://example.com", "https://user:pass@example.com",
                "https://exa mple.com", "https://example.com:notaport", "https://"):
        with pytest.raises(ValueError):
            shortcuts.Shortcut(url=bad)


def test_shortcut_label_is_the_name_or_the_host_without_www():
    assert shortcuts.Shortcut(name="  Docs ", url="https://www.python.org/").label == "Docs"
    assert shortcuts.Shortcut(url="https://www.python.org/").label == "python.org"
    with pytest.raises(ValueError):
        shortcuts.Shortcut(name="x" * 49, url="example.com")


def test_shortcuts_persist_and_hold_at_most_eight(tmp_path):
    for i in range(8):
        shortcuts.add(tmp_path, f"Site {i}", f"site{i}.example")
    with pytest.raises(ValueError, match="8 shortcuts"):
        shortcuts.add(tmp_path, "Nine", "nine.example")
    items = shortcuts.load(tmp_path)
    assert [item.label for item in items] == [f"Site {i}" for i in range(8)]
    assert items[0].url == "https://site0.example"
    shortcuts.change(tmp_path, 2, "Edited", "https://edited.example")
    assert shortcuts.load(tmp_path)[2].url == "https://edited.example"
    shortcuts.remove(tmp_path, 0)
    assert [item.label for item in shortcuts.load(tmp_path)] == ["Site 1", "Edited"] + [f"Site {i}" for i in range(3, 8)]
    for bad in (lambda: shortcuts.remove(tmp_path, 99),
                lambda: shortcuts.change(tmp_path, 99, "x", "x.example")):
        with pytest.raises(ValueError, match="no longer there"):
            bad()


def test_damaged_shortcut_file_reads_as_empty(tmp_path):
    (tmp_path / "shortcuts.json").write_text("{not json", encoding="utf-8")
    assert shortcuts.load(tmp_path) == []
    (tmp_path / "shortcuts.json").write_text('[{"name": "ok", "url": "https://ok.example"}, {"url": "javascript:x"}]', encoding="utf-8")
    assert [item.label for item in shortcuts.load(tmp_path)] == ["ok"]


def test_present_carries_host_and_subject_mark(tmp_path):
    shortcuts.add(tmp_path, "Docs", "https://www.python.org/docs")
    row = shortcuts.present(shortcuts.load(tmp_path))[0]
    assert row == {"name": "Docs", "url": "https://www.python.org/docs", "host": "www.python.org",
                   "hue": marks.hue("Docs"), "dots": marks.dots("Docs")}
    assert 0 <= row["hue"] < 360 and len(row["dots"]) == 16 and any(row["dots"])
    assert marks.dots("Docs") == marks.dots("Docs") and marks.hue("Docs") == marks.hue("Docs")


# ---------------------------------------------------------------------- API

@pytest.fixture
def home(tmp_path, monkeypatch):
    """The app with its AI service, preferences and shortcuts all pointed at a throwaway folder."""
    monkeypatch.setattr(archer_app, "DATA_DIR", tmp_path)
    monkeypatch.setattr(ai_routes, "DATA_DIR", tmp_path)
    with TestClient(app, base_url=BASE) as client:
        yield client, tmp_path


def token_from(response):
    return re.search(r'data-csrf="([^"]+)"', response.text)[1]


def same(token):
    return {"Origin": BASE, "Sec-Fetch-Site": "same-origin", "X-Archer-CSRF": token}


def test_shortcut_api_requires_same_origin_and_csrf(home):
    client, folder = home
    token = token_from(client.get("/"))
    body = {"action": "add", "name": "Docs", "url": "python.org"}
    assert client.post("/api/home/shortcuts", json=body).status_code == 403
    assert client.post("/api/home/shortcuts", json=body, headers={"Origin": BASE, "Sec-Fetch-Site": "cross-site", "X-Archer-CSRF": token}).status_code == 403
    assert client.post("/api/home/shortcuts", json=body, headers={**same(token), "X-Archer-CSRF": "wrong"}).status_code == 403
    response = client.post("/api/home/shortcuts", json=body, headers=same(token))
    assert response.status_code == 200
    row = response.json()["shortcuts"][0]
    assert row["url"] == "https://python.org" and row["name"] == "Docs" and row["host"] == "python.org"
    assert (folder / "shortcuts.json").exists()
    assert client.get("/api/home/shortcuts").json()["shortcuts"] == response.json()["shortcuts"]
    assert client.get("/api/home/shortcuts").headers["cache-control"] == "no-store"


def test_shortcut_api_edits_removes_and_explains_errors(home):
    client, _ = home
    token = token_from(client.get("/"))
    headers = same(token)
    client.post("/api/home/shortcuts", json={"action": "add", "name": "Docs", "url": "python.org"}, headers=headers)
    edited = client.post("/api/home/shortcuts", json={"action": "edit", "index": 0, "name": "Python", "url": "https://docs.python.org"}, headers=headers)
    assert edited.status_code == 200
    assert edited.json()["shortcuts"][0] == {**edited.json()["shortcuts"][0], "name": "Python", "url": "https://docs.python.org", "host": "docs.python.org"}
    bad = client.post("/api/home/shortcuts", json={"action": "add", "name": "x", "url": "javascript:alert(1)"}, headers=headers)
    assert bad.status_code == 400 and bad.json()["detail"] == "Enter a web address, like example.com."
    missing = client.post("/api/home/shortcuts", json={"action": "edit", "index": 4, "name": "x", "url": "x.example"}, headers=headers)
    assert missing.status_code == 400 and missing.json()["detail"] == "That shortcut is no longer there."
    removed = client.post("/api/home/shortcuts", json={"action": "remove", "index": 0}, headers=headers)
    assert removed.status_code == 200 and removed.json()["shortcuts"] == []
    assert client.post("/api/home/shortcuts", json={"action": "bogus"}, headers=headers).status_code == 422
    assert client.post("/api/home/shortcuts", json={"action": "remove"}, headers=headers).status_code == 400


def test_home_page_renders_saved_shortcuts_and_companion_manages_them(home):
    client, _ = home
    token = token_from(client.get("/"))
    client.post("/api/home/shortcuts", json={"action": "add", "name": "Docs", "url": "python.org"}, headers=same(token))
    page = client.get("/")
    assert page.headers["cache-control"] == "no-store"
    html = page.text
    assert 'data-shortcut-name="Docs"' in html and 'data-shortcut-url="https://python.org"' in html
    assert 'src="/api/favicon/python.org"' in html
    assert 'class="home-shortcut-mark"' in html and "is-lit" in html
    assert 'data-shortcut-dialog' not in html and 'data-shortcut-add' not in html
    companion = client.get('/app').text
    assert 'data-shortcut-dialog' in companion and 'data-shortcut-add' in companion
    assert 'data-home-try' not in html and 'home-try' not in html and 'home-chip' not in html
    assert 'href="/app#overview/start-page"' not in html
    assert html.index("data-shortcuts") < html.index("home-history") < html.index("</header>")


def test_home_displays_eight_shortcuts_and_api_refuses_a_ninth(home):
    client, _ = home
    token = token_from(client.get("/"))
    headers = same(token)
    for i in range(8):
        response = client.post("/api/home/shortcuts", json={"action": "add", "name": f"Site {i}", "url": f"https://site{i}.example"}, headers=headers)
        assert response.status_code == 200
    ninth = client.post("/api/home/shortcuts", json={"action": "add", "name": "Nine", "url": "https://nine.example"}, headers=headers)
    assert ninth.status_code == 400 and ninth.json()["detail"] == "Home holds 8 shortcuts. Remove one first."
    html = client.get("/").text
    assert html.count('class="home-shortcut" data-shortcut ') == 8
    assert 'data-shortcut-add' not in html


def test_home_preview_is_inert_and_only_self_framed(home):
    client, _ = home
    preview = client.get("/app/home-preview")
    csp = preview.headers["content-security-policy"]
    assert "frame-ancestors 'self'" in csp and "script-src 'self'" in csp
    assert "frame-ancestors 'none'" not in csp
    assert 'data-shortcut-dialog' not in preview.text and 'data-shortcut-add' not in preview.text
    assert 'data-home-settings' not in preview.text
    assert 'inert' in preview.text
    page = client.get("/")
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert "frame-src 'self'" in client.get("/app").headers["content-security-policy"]


# ------------------------------------------------------------ home settings

def test_home_settings_api_returns_defaults_and_guards_saves(home):
    client, folder = home
    token = token_from(client.get("/"))
    headers = same(token)
    got = client.get("/api/settings/home")
    assert got.status_code == 200 and got.headers["cache-control"] == "no-store"
    body = got.json()
    assert body["saved"] == body["defaults"] == home_settings.HomeSettings().model_dump()
    assert client.post("/api/settings/home", json={**body["saved"], "mode": "ai"}).status_code == 403
    assert client.post("/api/settings/home", json={**body["saved"], "mode": "ai"}, headers={"Origin": BASE, "Sec-Fetch-Site": "cross-site", "X-Archer-CSRF": token}).status_code == 403
    assert client.post("/api/settings/home", json={**body["saved"], "mode": "ai"}, headers={**headers, "X-Archer-CSRF": "wrong"}).status_code == 403
    assert client.post("/api/settings/home", json={**body["saved"], "mode": "nope"}, headers=headers).status_code == 400
    assert client.post("/api/settings/home", json={**body["saved"], "color": "green"}, headers=headers).status_code == 400
    assert client.post("/api/settings/home", json={**body["saved"], "background": "photo", "wallpaper": ""}, headers=headers).status_code == 400
    assert client.post("/api/settings/home", json={**body["saved"], "background": "photo", "wallpaper": "data:image/jpeg;base64,AAAA"}, headers=headers).status_code == 400
    assert not (folder / "home-settings.json").exists()
    saved = client.post("/api/settings/home", json={**body["saved"], "mode": "ai", "background": "color", "color": "#112233", "logo": False, "headline": "Hi there"}, headers=headers)
    assert saved.status_code == 200 and saved.json()["mode"] == "ai"
    assert (folder / "home-settings.json").exists()
    html = client.get("/").text
    assert "home-ai" in html and "Hi there" in html and "Search the web privately" not in html


def test_home_settings_accept_valid_jpeg_and_apply_photo(home):
    client, _ = home
    token = token_from(client.get("/"))
    headers = same(token)
    buffer = BytesIO()
    Image.new("RGB", (16, 10), (40, 80, 120)).save(buffer, "JPEG")
    photo = "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()
    body = {**home_settings.HomeSettings().model_dump(), "background": "photo", "wallpaper": photo}
    response = client.post("/api/settings/home", json=body, headers=headers)
    assert response.status_code == 200 and response.json()["wallpaper"] == photo
    html = client.get("/").text
    assert "data:image/jpeg;base64," in html and "home-preview" not in html
    preview = client.get("/app/home-preview").text
    assert "data:image/jpeg;base64," not in preview
