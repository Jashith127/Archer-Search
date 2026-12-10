"""Learn from a Chromium browser's own history: the searches you made elsewhere (Google, DuckDuckGo,
Archer itself), the pages you opened from them, and how often you visit each page and site.

Reads a temporary copy of the profile's `History` database (Chromium locks the live file), never
the file itself, and deletes the copy when done. Everything is written to Archer's own history
store on this computer; nothing is sent anywhere.

What is imported:
- searches, as rows of `searches` with `source='browser'`, each with the pages opened from it
  (`clicks`). A page counts as opened from a search when the browser linked the visit to it
  (`from_visit`, or `opener_visit` for a new tab), or, since many engines (Archer included) send
  no referrer, when it is a link visit made straight after the search, within `OPEN_WINDOW`
  seconds and with no other page in between (so a tab you switched to doesn't count). Archer searches Archer already recorded are not imported twice.
- every visited page (`browser_pages`: title, visit and typed counts, last visit), which gives
  site familiarity and "you've been here" marks for results.

An import replaces what the last import brought in for the time the browser still covers
(Chromium keeps about 90 days), so it can run again any time without duplicating anything, and
older imported searches stay until Archer's own `history_days` prunes them.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlsplit

from archer.config import settings
from archer.history import History, host_of, norm

log = logging.getLogger(__name__)

CHROMIUM_EPOCH = 11644473600  # seconds from 1601-01-01 (Chromium's epoch) to 1970-01-01
OPEN_WINDOW = 180              # seconds after a search in which a visited page counts as opened from it
REPEAT = 1800                  # the same search again within this is a reload, not another search
MAX_OPENED = 8                 # pages kept per search

LOCAL = Path(os.environ.get("LOCALAPPDATA", ""))
HOME = Path.home()
PROFILES = {
    "helium": [LOCAL / "imput/Helium/User Data", HOME / "Library/Application Support/net.imput.helium", HOME / ".config/net.imput.helium"],
    "chrome": [LOCAL / "Google/Chrome/User Data", HOME / "Library/Application Support/Google/Chrome", HOME / ".config/google-chrome"],
    "edge": [LOCAL / "Microsoft/Edge/User Data", HOME / "Library/Application Support/Microsoft Edge", HOME / ".config/microsoft-edge"],
    "brave": [LOCAL / "BraveSoftware/Brave-Browser/User Data", HOME / "Library/Application Support/BraveSoftware/Brave-Browser",
              HOME / ".config/BraveSoftware/Brave-Browser"],
}
LABELS = {"helium": "Helium", "chrome": "Chrome", "edge": "Edge", "brave": "Brave"}

# Search result pages: host pattern, query parameter, path prefix. Archer's own pages count too.
ENGINES = [
    (re.compile(r"(^|\.)google\.[a-z.]+$"), "q", "/search"),
    (re.compile(r"(^|\.)bing\.com$"), "q", "/search"),
    (re.compile(r"(^|\.)duckduckgo\.com$"), "q", "/"),
    (re.compile(r"(^|\.)search\.brave\.com$"), "q", "/search"),
    (re.compile(r"(^|\.)search\.yahoo\.com$"), "p", "/search"),
    (re.compile(r"(^|\.)ecosia\.org$"), "q", "/search"),
    (re.compile(r"(^|\.)startpage\.com$"), "query", "/"),
    (re.compile(r"(^|\.)perplexity\.ai$"), "q", "/search"),
    (re.compile(r"^(archer\.localhost|localhost|127\.0\.0\.1)$"), "q", "/search"),
    (re.compile(r"(^|\.)youtube\.com$"), "search_query", "/results"),
]
ARCHER_HOST = re.compile(r"^(archer\.localhost|localhost|127\.0\.0\.1)$")
# Pages never imported: browser internals, sign-in and account flows, local and private addresses.
SKIP_PAGE = re.compile(r"^(chrome|chrome-extension|edge|brave|about|file|data|javascript|devtools|view-source):|"
                       r"accounts\.google|/signin|/login|/oauth|/logout|[?&](token|code|session|sid|auth)=|"
                       r"^https?://(localhost|[^/]*\.localhost|[^/]*\.local|127(\.\d+){3}|10(\.\d+){3}|192\.168(\.\d+){2}|\[::1\])([:/]|$)|"
                       r"^https?://(mail\.google\.com|outlook\.[a-z.]+|web\.whatsapp\.com)/", re.I)
LINK = 0  # Chromium's core transition type for following a link
# Chromium also records site shortcuts and navigation as keyword "searches" (a GitHub repo path, an
# X profile, a YouTube video ID) and in-mail searches: none of these are web searches.
NOT_SEARCH_HOSTS = re.compile(r"(^|\.)(github\.com|x\.com|twitter\.com|mail\.google\.com|outlook\.(live|office)\.com|web\.whatsapp\.com)$")
NAVIGATION = re.compile(r"^[\w.-]+(/[\w.-]+)+/?$|^https?://")


def video_id(q: str) -> bool:
    """A YouTube video ID ("JepcA5TOAo0"), not an 11-letter word ("Shakespeare", "TRANSFORMER")."""
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{11}", q)) and (bool(re.search(r"[\d_-]", q)) or not (q.istitle() or q.isupper() or q.islower()))


def find_history(browser: str | None = None) -> tuple[str, Path] | None:
    """(browser, path of its default profile's History file), the named browser or the first found."""
    for name in ([browser] if browser else list(PROFILES)):
        for root in PROFILES.get(name, []):
            path = root / "Default" / "History"
            if path.is_file():
                return name, path
    return None


def installed() -> list[str]:
    return [name for name in PROFILES if find_history(name)]


def unix(micro: int) -> float:
    return micro / 1e6 - CHROMIUM_EPOCH


def search_of(url: str) -> tuple[str, str] | None:
    """(engine host, query) when this URL is a search results page."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    for pattern, key, path in ENGINES:
        if pattern.search(host) and parts.path.startswith(path):
            q = parse_qs(parts.query).get(key, [""])[0].strip()
            if q:
                return host, q
    return None


@dataclass
class Snapshot:
    """What one read of a browser's history found."""
    since: float = 0.0                                   # earliest visit the browser still keeps
    searches: list[dict] = field(default_factory=list)   # {"q", "at", "engine", "opened": [{"url", "title", "at"}]}
    pages: list[tuple] = field(default_factory=list)     # (url, title, host, visits, typed, last)


def read(path: Path, exclude: list[str] | None = None, until: float | None = None) -> Snapshot:
    """Read a copy of a Chromium History file. `exclude` drops searches and pages containing any of
    these words (case ignored); `until` (unix time) reads only what happened before it, for
    evaluating ranking on later searches (`scripts/eval_ranking.py`)."""
    excluded = [e.casefold() for e in exclude or [] if e.strip()]
    blocked = lambda *texts: any(e in (t or "").casefold() for e in excluded for t in texts)
    with tempfile.TemporaryDirectory(prefix="archer-") as tmp:
        copy = Path(tmp) / "History"
        shutil.copyfile(path, copy)
        db = sqlite3.connect(copy)
        try:
            cols = {r[1] for r in db.execute("PRAGMA table_info(visits)")}
            opener = "v.opener_visit" if "opener_visit" in cols else "0"
            rows = db.execute(f"SELECT v.id, v.visit_time, v.from_visit, {opener}, v.transition, u.id, u.url, u.title "
                              "FROM visits v JOIN urls u ON u.id = v.url ORDER BY v.visit_time").fetchall()
            typed = dict(db.execute("SELECT url_id, term FROM keyword_search_terms"))
            urls = db.execute("SELECT url, title, visit_count, typed_count, last_visit_time FROM urls WHERE hidden = 0").fetchall()
        finally:
            db.close()

    if until is not None:
        cut = (until + CHROMIUM_EPOCH) * 1e6
        rows = [r for r in rows if r[1] < cut]
        tally: dict[str, list] = {}
        for _v, micro, _f, _o, transition, _u, url, title in rows:
            t = tally.setdefault(url, [url, title, 0, 0, 0])
            t[2] += 1
            t[3] += transition & 0xFF == 1  # typed
            t[4] = max(t[4], micro)
        urls = [tuple(t) for t in tally.values()]
    snap = Snapshot(since=unix(rows[0][1]) if rows else time.time())
    by_visit: dict[int, dict] = {}
    for visit_id, micro, _from, _opener, _tr, url_id, url, _title in rows:
        found = search_of(url)
        term = typed.get(url_id)
        if not found and not term:
            continue
        engine, q = found if found else ((urlsplit(url).hostname or "").lower(), term)
        q = re.sub(r"\s+", " ", (term or q)).strip()
        if not q or NOT_SEARCH_HOSTS.search(engine) or NAVIGATION.match(q) or video_id(q) or blocked(q, url):
            continue
        at = unix(micro)
        last = snap.searches[-1] if snap.searches else None
        if last and last["q"].casefold() == q.casefold() and at - last["at"] < REPEAT:
            by_visit[visit_id] = last  # a reload, back/forward or a tab switch of the same search
            continue
        entry = {"q": q[:300], "at": at, "engine": engine, "opened": []}
        snap.searches.append(entry)
        by_visit[visit_id] = entry

    after: dict | None = None  # the search the previous visit belonged to, if it was one
    prev_at = 0.0
    for visit_id, micro, from_visit, opener_visit, transition, _url_id, url, title in rows:
        at = unix(micro)
        if visit_id in by_visit:
            after, prev_at = by_visit[visit_id], at
            continue
        entry = by_visit.get(from_visit) or by_visit.get(opener_visit)
        if entry is None and after is not None and not from_visit and not opener_visit \
                and transition & 0xFF == LINK and at - prev_at <= OPEN_WINDOW:
            entry = after
        after = None
        if entry is None or search_of(url) or SKIP_PAGE.search(url) or blocked(url, title):
            continue
        if len(entry["opened"]) < MAX_OPENED and all(o["url"] != url for o in entry["opened"]):
            entry["opened"].append({"url": url[:2000], "title": (title or "")[:300], "at": at})

    for url, title, visits, typed_n, last in urls:
        if not last or SKIP_PAGE.search(url) or search_of(url) or blocked(url, title) or not url.startswith(("http://", "https://")):
            continue
        snap.pages.append((url[:2000], (title or "")[:300], host_of(url), int(visits or 0), int(typed_n or 0), unix(last)))
    return snap


def store(history: History, snap: Snapshot) -> dict:
    """Write a snapshot into the history store, replacing what earlier imports brought in for the
    time it covers. Returns counts."""
    archer_own = {}  # norm -> times Archer itself recorded that search (not imported twice)
    for r in history._q("SELECT norm, at, last_at FROM searches WHERE source=''"):
        archer_own.setdefault(r["norm"], []).append((r["at"] - 120, r["last_at"] + REPEAT))
    keep = []
    for s in snap.searches:
        key = norm(s["q"])[:300]
        if ARCHER_HOST.search(s["engine"]) and any(a <= s["at"] <= b for a, b in archer_own.get(key, ())):
            continue
        keep.append((key, s))

    with history._lock:
        db = history.db
        db.execute("BEGIN")
        try:
            db.execute("DELETE FROM searches WHERE source='browser' AND at>=?", (snap.since,))
            counts: dict[str, int] = {r["norm"]: r["n"] for r in db.execute("SELECT norm, MAX(count) AS n FROM searches GROUP BY norm")}
            opened = 0
            for key, s in keep:
                counts[key] = counts.get(key, 0) + 1
                cur = db.execute("INSERT INTO searches(q, norm, tab, mode, about, hero, at, last_at, count, source) "
                                 "VALUES (?,?,?,?,?,?,?,?,?,?)", (s["q"], key, "all", "search", "", "", s["at"], s["at"], counts[key], "browser"))
                rows = [(cur.lastrowid, o["url"], o["title"], host_of(o["url"]), "", i, o["at"]) for i, o in enumerate(s["opened"])]
                db.executemany("INSERT INTO clicks(search_id, url, title, host, snippet, position, at) VALUES (?,?,?,?,?,?,?)", rows)
                opened += len(rows)
            db.execute("DELETE FROM browser_pages")
            db.executemany("INSERT OR REPLACE INTO browser_pages(url, title, host, visits, typed, last) VALUES (?,?,?,?,?,?)", snap.pages)
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    history.version += 1  # cached vectors and contexts reload
    history.drop_orphan_vectors()
    history.scrub()
    return {"searches": len(keep), "opened": opened, "pages": len(snap.pages)}


def run(history: History, browser: str | None = None, exclude: list[str] | None = None) -> dict:
    """Find, read and store a browser's history. Raises LookupError when no history is found and
    OSError when the file can't be copied."""
    found = find_history(browser)
    if not found:
        raise LookupError(f"No {LABELS.get(browser or '', 'browser')} history was found on this computer.")
    name, path = found
    started = time.perf_counter()
    snap = read(path, exclude)
    counts = store(history, snap)
    return counts | {"browser": name, "seconds": round(time.perf_counter() - started, 2), "at": time.time()}


# ---------------------------------------------------------------- keeping in step
SYNC_EVERY = 6 * 3600   # seconds between imports while "Learn from browser history" is on
FIRST_SYNC = 30         # seconds after Archer starts, so the import never competes with the first searches
_running = threading.Lock()
last: dict = {}         # the latest import's counts, or {"error", "at"}


def enabled() -> bool:
    return settings.history and settings.history_import != "off"


def sync(history: History) -> dict | None:
    """Import now when the setting allows it. One import at a time; None when skipped."""
    if not enabled() or not _running.acquire(blocking=False):
        return None
    try:
        result = run(history, None if settings.history_import == "auto" else settings.history_import)
    except (LookupError, OSError, sqlite3.Error) as exc:
        result = {"error": str(exc) if isinstance(exc, LookupError) else "Archer couldn't read the browser's history file.",
                  "at": time.time()}
        log.warning("browser history import failed: %s", type(exc).__name__)
    finally:
        _running.release()
    last.clear()
    last.update(result)
    return result


async def keep_synced(history: History, personalizer: Callable[[], object]) -> None:
    """Re-import every SYNC_EVERY seconds while the setting is on, then compute the new searches'
    and pages' vectors, so the first search after an import doesn't pay for them."""
    await asyncio.sleep(FIRST_SYNC)
    while True:
        try:
            if await asyncio.to_thread(sync, history):
                await personalizer().prepare()
        except Exception as exc:  # never let the loop die; the next round tries again
            log.warning("browser history sync failed: %s", type(exc).__name__)
        await asyncio.sleep(SYNC_EVERY)
