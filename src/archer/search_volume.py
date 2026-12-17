"""On-demand Helium web search counts. Only aggregates leave this function."""
import shutil
import sqlite3
import tempfile
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from archer import browser_history as history


def report():
    source = history.find_history("helium")
    if not source:
        return {"error": "No default Helium profile found on this computer."}
    try:
        with tempfile.TemporaryDirectory(prefix="archer-count-") as folder:
            path = Path(folder) / "History"
            shutil.copyfile(source[1], path)
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                return count(db, datetime.now(timezone.utc))
    except (OSError, sqlite3.Error):
        return {"error": "Could not read Helium history. Close Helium and try again."}


def count(db, now):
    start = db.execute("SELECT min(visit_time) FROM visits WHERE visit_time>0").fetchone()[0]
    if not start:
        return {"error": "Helium has no saved visits."}
    since = datetime.fromtimestamp(history.unix(start), timezone.utc)
    monthly = Counter()
    last = {}
    rolling = 0
    rows = db.execute("""SELECT v.visit_time, u.url FROM visits v JOIN urls u ON u.id=v.url
                         WHERE (v.transition & 255) NOT IN (3,4,8) AND (v.transition & 16777216)=0
                         AND u.url LIKE '%?%' ORDER BY v.visit_time""")
    for micro, url in rows:
        try:
            match = history.search_of(url)
            if not match or match[0].endswith("youtube.com"):
                continue
            params = parse_qs(urlsplit(url).query)
        except ValueError:
            continue
        if history.ARCHER_HOST.match(match[0]) and params.get("tab", ["all"])[0] != "all":
            continue
        if params.get("udm", [""])[0] in ("2", "7") or params.get("tbm"):
            continue
        key = " ".join(match[1].casefold().split())
        at = history.unix(micro)
        if not key or at > now.timestamp() or at - last.get(key, 0) < 600:
            continue
        last[key] = at
        monthly[datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m")] += 1
        rolling += at >= now.timestamp() - 30 * 86400
    return {"since": since.date().isoformat(), "monthly": dict(monthly), "rolling": rolling,
            "days": min(30, (now - since).days), "month": now.strftime("%Y-%m")}
