"""Learning from a browser's own history: reading a Chromium History file, storing it idempotently,
and the ranking signals it feeds (site familiarity, visited marks, the site-name rule)."""
import asyncio
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from archer import browser_history as bh
from archer.app import app
from archer.config import settings
from archer.history import History
from archer.personalize import Personalizer
from archer.quality import W_SITE_IN_QUERY, W_SITE_IS_QUERY, site_named
from archer.searxng import Result

from test_app import BASE
from test_history import SAME, csrf

NOW = time.time()
LINK, TYPED, RELOAD = 0, 1, 8


def micro(at: float) -> int:
    return int((at + bh.CHROMIUM_EPOCH) * 1e6)


def chromium(path, visits, terms=()):
    """A minimal Chromium History file. `visits`: (id, url, title, seconds ago, transition, from, opener)."""
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT, title TEXT, visit_count INTEGER, typed_count INTEGER,
                           last_visit_time INTEGER, hidden INTEGER DEFAULT 0);
        CREATE TABLE visits (id INTEGER PRIMARY KEY, url INTEGER, visit_time INTEGER, from_visit INTEGER,
                             transition INTEGER, opener_visit INTEGER);
        CREATE TABLE keyword_search_terms (keyword_id INTEGER, url_id INTEGER, term TEXT, normalized_term TEXT);""")
    ids = {}
    for vid, url, title, ago, transition, from_visit, opener in visits:
        uid = ids.setdefault(url, len(ids) + 1)
        at = micro(NOW - ago)
        db.execute("INSERT OR IGNORE INTO urls VALUES (?,?,?,0,0,?,0)", (uid, url, title, at))
        db.execute("UPDATE urls SET visit_count = visit_count + 1, typed_count = typed_count + ?, last_visit_time = MAX(last_visit_time, ?), "
                   "title = ? WHERE id = ?", (int(transition == TYPED), at, title, uid))
        db.execute("INSERT INTO visits VALUES (?,?,?,?,?,?)", (vid, uid, at, from_visit, transition, opener))
    for url, term in terms:
        db.execute("INSERT INTO keyword_search_terms VALUES (1, ?, ?, ?)", (ids[url], term, term.lower()))
    db.commit()
    db.close()


G = "https://www.google.com/search?q="
VISITS = [
    # a Google search, and the result the browser linked to it
    (1, G + "rust+lifetimes", "rust lifetimes - Google Search", 3000, TYPED, 0, 0),
    (2, "https://doc.rust-lang.org/book/ch10-03-lifetime-syntax.html", "Validating References with Lifetimes", 2990, LINK, 1, 0),
    # a reload of the same search is the same search
    (3, G + "rust+lifetimes", "rust lifetimes - Google Search", 2980, RELOAD, 0, 0),
    # Archer sends no referrer: a link visit straight after the search counts ...
    (4, "http://archer.localhost:4747/search?q=excalidraw", "excalidraw - Archer", 2000, TYPED, 0, 0),
    (5, "https://excalidraw.com/", "Excalidraw", 1995, LINK, 0, 0),
    # ... but not a tab you switched to, nor a page after another page
    (6, G + "dune+3", "dune 3 - Google Search", 1500, TYPED, 0, 0),
    (7, "https://github.com/some/repo", "some/repo", 1490, TYPED, 0, 0),
    (8, "https://news.example.com/a", "Unrelated", 1485, LINK, 0, 0),
    # a result opened in a new tab carries the search as its opener
    (9, "https://en.wikipedia.org/wiki/Dune_Part_Three", "Dune: Part Three", 1480, LINK, 0, 6),
    # never imported: mail, sign-in, local addresses
    (10, "https://mail.google.com/mail/u/0/#inbox/abc", "Inbox (3) - private subject", 1000, LINK, 0, 0),
    (11, "https://accounts.google.com/signin/v2", "Sign in", 990, LINK, 0, 0),
    (12, "http://127.0.0.1:8000/admin", "Admin", 980, TYPED, 0, 0),
    (13, "https://github.com/other/repo", "other/repo", 900, TYPED, 0, 0),
]


@pytest.fixture
def history_file(tmp_path):
    path = tmp_path / "History"
    chromium(path, VISITS)
    return path


@pytest.fixture
def store(tmp_path):
    h = History(tmp_path / "h.sqlite3")
    yield h
    h.close()


def opened(snap):
    return {s["q"]: [o["url"] for o in s["opened"]] for s in snap.searches}


def test_reads_searches_and_the_pages_opened_from_them(history_file):
    snap = bh.read(history_file)
    assert [s["q"] for s in snap.searches] == ["rust lifetimes", "excalidraw", "dune 3"]
    got = opened(snap)
    assert got["rust lifetimes"] == ["https://doc.rust-lang.org/book/ch10-03-lifetime-syntax.html"]
    assert got["excalidraw"] == ["https://excalidraw.com/"]
    # the typed GitHub visit and the page after it are not results of "dune 3"; the new tab is
    assert got["dune 3"] == ["https://en.wikipedia.org/wiki/Dune_Part_Three"]


def test_private_and_local_pages_are_never_imported(history_file):
    snap = bh.read(history_file)
    urls = {p[0] for p in snap.pages}
    assert not any("mail.google" in u or "accounts.google" in u or "127.0.0.1" in u for u in urls)
    assert "https://github.com/some/repo" in urls
    assert not any(u.startswith(G) for u in urls)  # results pages are searches, not visits


def test_exclude_drops_searches_and_pages(history_file):
    snap = bh.read(history_file, exclude=["DUNE"])
    assert "dune 3" not in opened(snap)
    assert not any("Dune" in p[1] for p in snap.pages)


def test_until_reads_only_the_past(history_file):
    snap = bh.read(history_file, until=NOW - 1800)
    assert [s["q"] for s in snap.searches] == ["rust lifetimes", "excalidraw"]
    assert not any("other/repo" in p[0] for p in snap.pages)


def test_storing_twice_changes_nothing(history_file, store):
    snap = bh.read(history_file)
    first = bh.store(store, snap)
    bh.store(store, snap)
    stats = store.stats()
    assert first == {"searches": 3, "opened": 3, "pages": stats["pages"]}
    assert stats["searches"] == stats["imported"] == 3 and stats["clicks"] == 3


def test_archer_searches_already_recorded_are_not_doubled(history_file, store):
    store.record_search("excalidraw", now=NOW - 2001)
    bh.store(store, bh.read(history_file))
    assert [e["q"] for e in store.entries() if e["q"] == "excalidraw"] == ["excalidraw"]
    assert store.stats()["imported"] == 2


def test_forgetting_imports_keeps_your_own_searches(history_file, store):
    store.record_search("my own search")
    bh.store(store, bh.read(history_file))
    store.forget_imported()
    stats = store.stats()
    assert stats["searches"] == 1 and stats["imported"] == 0 and stats["pages"] == 0 and stats["clicks"] == 0


def test_clear_removes_visited_pages_too(history_file, store):
    bh.store(store, bh.read(history_file))
    store.clear()
    assert store.stats()["pages"] == 0


def result(url, title):
    host = url.split("/")[2].removeprefix("www.")
    return Result(title=title, url=url, host=host, crumbs=[], content=title, engines=["duckduckgo"])


def test_visited_pages_are_marked_and_sites_you_use_are_familiar(history_file, store):
    bh.store(store, bh.read(history_file))
    p = Personalizer(store)
    familiar = p.familiar(NOW)
    # github.com: two typed visits; excalidraw.com: one link visit; never-visited sites: nothing
    assert familiar["github.com"] > familiar["excalidraw.com"] > 0
    assert "example.org" not in familiar and "mail.google.com" not in familiar
    page = [result("https://excalidraw.com/", "Excalidraw")]
    out = asyncio.run(Personalizer(store).personalize("drawing app", page))
    assert out.results[0].visited > 0


def test_site_name_rule():
    assert site_named("hostinger", "hostinger.com") == W_SITE_IS_QUERY
    assert site_named("discord phoenix download reddit", "reddit.com") == W_SITE_IN_QUERY
    assert site_named("unity hub download", "docs.unity.com") == W_SITE_IN_QUERY
    assert site_named("why is reddit down today in my area", "reddit.com") == 0  # too many words to be a way to the site
    assert site_named("go", "go.dev") == 0


def test_new_searches_join_the_index_without_a_rebuild(store):
    p = Personalizer(store)
    store.record_search("rust lifetimes explained", now=NOW - 100)
    asyncio.run(p.personalize("anything", []))
    built = p._index
    store.record_search("rust borrow checker lifetimes", now=NOW - 50)
    out = asyncio.run(p.personalize("rust lifetimes", []))
    assert p._index is built  # extended in place
    assert {r["q"] for r in out.related} >= {"rust lifetimes explained", "rust borrow checker lifetimes"}
    store.delete_query("rust lifetimes explained")
    out = asyncio.run(p.personalize("rust lifetimes", []))
    assert p._index is not built and "rust lifetimes explained" not in {r["q"] for r in out.related}


def test_sync_respects_the_setting_and_paused_history(history_file, store, monkeypatch):
    monkeypatch.setattr(bh, "find_history", lambda browser=None: ("helium", history_file))
    monkeypatch.setattr(settings, "history_import", "off")
    assert bh.sync(store) is None
    monkeypatch.setattr(settings, "history_import", "helium")
    monkeypatch.setattr(settings, "history", False)
    assert bh.sync(store) is None and store.stats()["imported"] == 0
    monkeypatch.setattr(settings, "history", True)
    assert bh.sync(store)["searches"] == 3


def test_import_route_is_guarded_and_needs_the_setting(history_file, monkeypatch):
    monkeypatch.setattr(bh, "find_history", lambda browser=None: ("helium", history_file))
    with TestClient(app, base_url=BASE) as client:
        headers = {**SAME, "X-Archer-CSRF": csrf(client)}
        assert client.post("/api/history/import", headers=SAME).status_code == 403
        monkeypatch.setattr(settings, "history_import", "off")
        assert client.post("/api/history/import", headers=headers).status_code == 400
        monkeypatch.setattr(settings, "history_import", "auto")
        got = client.post("/api/history/import", headers=headers).json()
        assert got["imported"]["searches"] == 3 and got["stats"]["imported"] == 3
