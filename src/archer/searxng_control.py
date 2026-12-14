"""What the companion app's SearXNG monitor reads and does: the instance's state, its engines, its recent
log, start/stop/restart, a test search and installing the pinned release.

Works for all three places SearXNG can run (settings.searxng_runtime): Archer's own native process,
a Docker container, or an external instance Archer can only look at.
"""
import asyncio
import re
import sys
import threading
import time

import httpx

from archer import companion, searxng
from archer.config import settings

# The result types Archer asks SearXNG for.
CATEGORIES = ("general", "images", "videos", "news")

_busy = ""  # "starting" | "stopping" | "restarting" while an action from the app is running
_install = {"running": False, "line": "", "error": ""}
_engines: dict = {}  # last /config reply per address, so switches stay visible while it's stopped


class ControlError(Exception):
    """An action couldn't run; the message is meant for the user."""


def _native():
    from archer import searxng_local
    return searxng_local


def _address() -> str:
    return (_native().url() if settings.searxng_runtime == "native" else settings.searxng_url).rstrip("/")


async def _beat(client: httpx.AsyncClient, url: str) -> int | None:
    """Milliseconds SearXNG took to answer its health check, or None."""
    start = time.perf_counter()
    try:
        reply = await client.get(url + "/healthz", timeout=1.5)
    except (httpx.HTTPError, httpx.InvalidURL):
        return None
    return max(1, round((time.perf_counter() - start) * 1000)) if reply.status_code == 200 else None


def resting() -> list[dict]:
    """Engines Archer saw pushing back, and SearXNG as a whole if it did."""
    now = time.time()
    return [{"engine": e["engine"], "reason": e["reason"], "seconds": max(0, round(e["until"] - now))}
            for e in searxng.active_limits() if e["provider"] in ("", "searxng")]


async def snapshot(client: httpx.AsyncClient) -> dict:
    runtime, url = settings.searxng_runtime, _address()
    out = {"runtime": runtime, "url": url, "selected": settings.search_provider == "searxng", "latency": None,
           "uptime": None, "release": None, "update": False, "installed": True, "resting": resting(),
           "autostart": settings.searxng_autostart, "install": dict(_install)}
    latency = None
    if runtime == "native":
        local = _native()
        info = await asyncio.to_thread(local.status)
        out.update(release=info["release"], update=info["update"], installed=info["installed"], uptime=local.uptime())
        if not info["installed"]:
            state = "not_installed"
        elif local.starting():
            state = "starting"
        elif local.running():
            latency = await _beat(client, url)
            state = "running" if latency is not None else "unresponsive"
        elif local.crashed():
            state = "crashed"
        elif not await asyncio.to_thread(local.port_free, local.port()):
            state = "blocked"  # another program holds the port
        else:
            state = "stopped"
    else:
        latency = await _beat(client, url)
        state = "running" if latency is not None else "stopped" if runtime == "docker" else "unreachable"
    if _busy:
        state = _busy
    elif state == "running" and out["resting"]:
        state = "resting"
    out.update(state=state, latency=latency,
               controls=runtime == "native" or (runtime == "docker" and bool(settings.searxng_container)))
    return out


def _start() -> bool:
    if settings.searxng_runtime == "native":
        return companion._start_native()
    return companion.start_container(settings.searxng_container)


def _stop() -> None:
    if settings.searxng_runtime == "native":
        _native().stop()
    else:
        companion._docker("stop", settings.searxng_container, timeout=60)


async def act(action: str) -> None:
    """start, stop or restart the SearXNG Archer manages. A restart also forgets rate limits."""
    global _busy
    runtime = settings.searxng_runtime
    if runtime == "external" or (runtime == "docker" and not settings.searxng_container):
        raise ControlError("Archer only queries this SearXNG, so start and stop it where it runs.")
    if _busy:
        raise ControlError("SearXNG is already " + _busy + ".")
    try:
        if action in ("stop", "restart"):
            _busy = "stopping" if action == "stop" else "restarting"
            await asyncio.to_thread(_stop)
        if action in ("start", "restart"):
            _busy = "starting" if action == "start" else "restarting"
            searxng.reset_limits()
            if not await asyncio.to_thread(_start):
                lines = log_lines(1)
                raise ControlError("SearXNG didn't start." + (" " + lines[0] if lines else ""))
    finally:
        _busy = ""


_URL_QUERY = re.compile(r"(https?://[^\s'\"?]+)\?[^\s'\"]*")
_QUERY_FIELD = re.compile(r"(['\"]q(?:uery)?['\"]\s*:\s*)(['\"]).*?\2|\b(q|query)=[^&\s'\"]+")


def redact(line: str) -> str:
    """SearXNG's log without what was searched for."""
    line = _URL_QUERY.sub(r"\1?…", line)
    return _QUERY_FIELD.sub(lambda m: m.group(1) + "'…'" if m.group(1) else m.group(3) + "=…", line)


def log_lines(count: int = 60) -> list[str]:
    """The newest lines of the native server's output, which lives in memory only."""
    if settings.searxng_runtime != "native" or "archer.searxng_local" not in sys.modules:
        return []
    return [redact(line)[:300] for line in _native().log_lines() if line.strip()][-count:]


def off_engines() -> set[str]:
    return {part for part in settings.searxng_engines_off.split(",") if part}


async def engines(client: httpx.AsyncClient) -> dict:
    """The instance's engines per result type, with the ones switched off and resting marked."""
    url = _address()
    try:
        reply = await client.get(url + "/config", timeout=4)
        listed = reply.json()["engines"] if reply.status_code == 200 else []
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError):
        listed = []
    found = {}
    for engine in listed:
        if not isinstance(engine, dict) or not engine.get("enabled") or not isinstance(engine.get("name"), str):
            continue
        for category in engine.get("categories") or []:
            token = f"{engine['name']}__{category}"
            # Archer already leaves some out of every search (searxng.DISABLED_ENGINES).
            if category in CATEGORIES and "," not in engine["name"] and token not in searxng.DISABLED_ENGINES.split(","):
                found.setdefault(category, []).append(engine["name"])
    if found:
        _engines[url] = found
    found = _engines.get(url, {})
    off = off_engines()
    limited = {e["engine"].lower() for e in resting()}
    return {"live": bool(listed), "groups": [
        {"category": c, "engines": [{"name": n, "token": f"{n}__{c}", "on": f"{n}__{c}" not in off,
                                     "resting": re.split(r"[ .]", n)[0].lower() in limited} for n in sorted(found[c])]}
        for c in CATEGORIES if c in found]}


async def test_search(search) -> dict:
    """One plain search sent straight to SearXNG (no cache, no fallback): what answered and how fast."""
    start = time.perf_counter()
    reply = await search._searxng("wikipedia", "general", 1, False)
    if reply.error:
        return {"ok": False, "message": reply.error}
    answered = sorted({engine for result in reply.results for engine in result.engines})
    failed = [f"{name} ({why})" for name, why in reply.unresponsive]
    for name, why in reply.unresponsive:  # so the monitor shows it resting too
        if searxng.RATE_LIMITED.search(why):
            searxng.note_limit(name, why)
    return {"ok": bool(reply.results), "message": f"{len(reply.results)} results in "
            f"{time.perf_counter() - start:.1f} s" + (f" from {', '.join(answered)}" if answered else "")
            + (f". No answer from {', '.join(failed)}" if failed else "") + "."}


def install() -> None:
    """Install the pinned release in the background, switch to it and restart."""
    if settings.searxng_runtime != "native":
        raise ControlError("Archer only installs the SearXNG it runs itself.")
    if _install["running"]:
        return
    _install.update(running=True, line="Starting", error="")

    def work():
        local = _native()
        try:
            release = local.install(progress=lambda line: _install.update(line=line[:200]))
            local.stop()
            state = local.load_state()
            state["current"] = release.name
            local.save_state(state)
            _install.update(line="Starting SearXNG")
            companion._start_native()
            _install.update(line="Done")
        except Exception as exc:  # shown in the app; a half-built release is removed by install()
            _install.update(error=str(exc)[:200], line="")
        finally:
            _install["running"] = False

    threading.Thread(target=work, daemon=True, name="searxng-install").start()
