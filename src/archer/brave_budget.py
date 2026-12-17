"""Local Brave Search reservations. No queries, credentials or response bodies on disk."""
import asyncio
import sqlite3
import hashlib

import httpx
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal

from archer.config import DATA_DIR, settings

DB = DATA_DIR / "brave-usage.sqlite3"
PER_USD = 200  # Search plan, $5 per 1,000 requests


class Unavailable(Exception):
    pass


def month():
    return datetime.now(timezone.utc).strftime("%Y-%m")


def account(key):
    return hashlib.sha256(key.encode()).hexdigest()


def _usage(*, reserve=False, report=None, sync=None):
    period = month()
    try:
        DB.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(DB, timeout=0.5)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS usage (period TEXT PRIMARY KEY, "
                       "calls INTEGER NOT NULL CHECK(calls >= 0), quota INTEGER)")
            db.execute("CREATE TABLE IF NOT EXISTS admin (period TEXT, account TEXT, total INTEGER, "
                       "external INTEGER, synced TEXT, PRIMARY KEY(period, account))")
            if reserve or report or sync:
                db.execute("BEGIN IMMEDIATE")
            if report:
                period, remaining = report
                # Responses may arrive out of order. Never raise an observed ceiling.
                db.execute("UPDATE usage SET quota=min(coalesce(quota, ?), ?) WHERE period=?",
                           (remaining, remaining, period))
                return
            calls, quota = db.execute("SELECT calls, quota FROM usage WHERE period=?", (period,)).fetchone() or (0, None)
            identity = account(settings.brave_admin_key)
            if sync:
                stamp, owner, total, baseline = sync
                if period != stamp or owner != identity:
                    raise Unavailable("Settings or month changed. Sync again.")
                db.execute("INSERT INTO admin VALUES (?, ?, ?, ?, ?) ON CONFLICT(period, account) "
                           "DO UPDATE SET total=excluded.total, external=max(admin.external,excluded.external), "
                           "synced=excluded.synced",
                           (period, owner, total, max(0, total - baseline), datetime.now(timezone.utc).strftime("%d %b %H:%M UTC")))
            total, external, synced = db.execute(
                "SELECT total,external,synced FROM admin WHERE period=? AND account=?",
                (period, identity)).fetchone() or (None, 0, None)
            prior = settings.brave_prior_calls if settings.brave_prior_month == period else 0
            limit = int(Decimal(str(settings.brave_monthly_usd)) * PER_USD)
            left = max(0, limit - max(prior, external) - calls)
            if reserve:
                if not left:
                    raise Unavailable("Brave Search reached Archer's monthly spending limit.")
                if quota == 0:
                    raise Unavailable("Brave reported no remaining allowance this month.")
                db.execute("INSERT INTO usage VALUES (?, 1, NULL) ON CONFLICT(period) DO UPDATE "
                           "SET calls=calls+1, quota=quota-1", (period,))
                return period
            return dict(month=period, calls=calls, prior=prior, remaining=left, quota=quota, per_usd=PER_USD,
                        admin_total=total, external=external, synced=synced, sync_error=sync_error if settings.brave_admin_key else "")
    except (sqlite3.Error, OSError) as exc:
        raise Unavailable("Brave Search paused because Archer couldn't read or save usage.") from exc


def snapshot():
    try:
        return _usage()
    except Unavailable as exc:
        return {"error": str(exc)}


async def request(client, url, **kwargs):
    # Commit before sending. Timeouts and cancelled requests may still be billed.
    period = await asyncio.to_thread(_usage, reserve=True)
    response = await client.get(url, follow_redirects=False, **kwargs)
    remaining = None
    if response.status_code == 402:
        remaining = 0
    else:
        try:
            # Window 0 is per second. A zero monthly limit means no request quota.
            if int(response.headers["X-RateLimit-Limit"].split(",")[1]) > 0:
                remaining = max(0, int(response.headers["X-RateLimit-Remaining"].split(",")[1]))
        except (IndexError, KeyError, ValueError):
            pass
    if remaining is not None:
        try:
            await asyncio.to_thread(_usage, report=(period, remaining))
        except Unavailable:
            pass  # The reservation already committed. Keep any results we received.
    return response


sync_error = ""


async def sync_usage(client, value=""):
    """Read the monthly billed Search total. Never store data from an unsaved key."""
    global sync_error
    key = value or settings.brave_admin_key
    if not key.startswith("bsk_admin_live_") or not key.isascii() or not key.isprintable():
        return {"ok": False, "message": "Enter a Brave Admin key with usage:read."}
    try:
        baseline = await asyncio.to_thread(_usage)
        period = baseline["month"]
        params = {"starting_at": period + "-01T00:00:00Z", "bucket_width": "1mo", "group_by": "plan_id"}
        total = 0
        async with asyncio.timeout(7):
            for _ in range(10):
                response = await client.get("https://api.search.brave.com/admin/v1/usage",
                                            headers={"Authorization": "Bearer " + key}, params=params,
                                            follow_redirects=False, timeout=5)
                if response.status_code in (401, 403):
                    raise Unavailable("Check your Brave Admin key and its usage:read permission.")
                response.raise_for_status()
                data = response.json()
                for bucket in data["data"]:
                    if not bucket["starting_at"].startswith(period + "-01"):
                        raise ValueError
                    for row in bucket["results"]:
                        plan = data["plans"][row["plan_id"]]
                        if plan["name"].casefold() == "search":
                            if type(row["requests"]) is not int or row["requests"] < 0:
                                raise ValueError
                            total += row["requests"]
                if not data["has_more"]:
                    break
                params["page"] = data["next_page"]
            else:
                raise ValueError
        saved = key == settings.brave_admin_key
        if saved:
            await asyncio.to_thread(_usage, sync=(period, account(key), total, baseline["calls"]))
            sync_error = ""
        return {"ok": True, "message": f"{total:,} Search requests this month." +
                ("" if saved else " Save the key to apply usage.")}
    except (Unavailable, httpx.HTTPError, TimeoutError, KeyError, TypeError, ValueError, AttributeError) as exc:
        message = str(exc) if isinstance(exc, Unavailable) else "Brave sync failed. Previous counts still apply."
        if key == settings.brave_admin_key:
            sync_error = message
        return {"ok": False, "message": message}


async def keep_synced(client):
    while True:
        if settings.brave_admin_key:
            await sync_usage(client)
        await asyncio.sleep(300)
