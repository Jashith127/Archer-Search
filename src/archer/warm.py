"""Work the results page will ask for, started on the server as soon as it is known.

The page's lazy rows (pictures, news, cast, filmography, works) are fetched by archer.js, which
runs only once the whole streamed page has arrived, so after the knowledge panel. Starting the
same calls here when the results (or the panel) are ready means the browser's request joins a
task that is already running, or finds the answer in the source's own cache.

Each task is keyed by what it fetches; `shared` awaits a running one instead of starting a second
copy (in-flight deduplication), and it is shielded, so a browser that navigates away mid-request
doesn't cancel work another request is waiting on. Nothing here writes to disk or calls an AI.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable

log = logging.getLogger(__name__)

MAX_TASKS = 256  # a bound, in case a burst of searches outruns the upstreams
KEEP = 60        # seconds a finished answer stays joinable (a prefetch that beat the page's own ask)

_tasks: dict[tuple, asyncio.Task] = {}


def start(key: tuple, factory: Callable[[], Awaitable]) -> asyncio.Task | None:
    """Begin `factory()` under `key` unless it is already running. Errors are kept on the task,
    and logged only when nobody awaited it."""
    task = _tasks.get(key)
    if task is not None and task.get_loop() is asyncio.get_running_loop():
        return task
    if len(_tasks) >= MAX_TASKS:
        return None
    task = asyncio.ensure_future(factory())
    _tasks[key] = task

    def forget(t: asyncio.Task = task, key=key) -> None:
        if _tasks.get(key) is t:
            _tasks.pop(key)

    def done(t: asyncio.Task, key=key) -> None:
        if t.cancelled() or t.exception() is not None:
            if not t.cancelled():
                log.debug("warm-up %s failed: %s", key[0], type(t.exception()).__name__)
            forget(t, key)  # a failure is never served from here: the next ask tries again
        else:
            asyncio.get_running_loop().call_later(KEEP, forget, t, key)
    task.add_done_callback(done)
    return task


async def shared(key: tuple, factory: Callable[[], Awaitable]):
    """The result of `factory()`, joining a warm-up already running under `key`."""
    task = start(key, factory)
    if task is None:
        return await factory()
    return await asyncio.shield(task)


def pending() -> int:
    return len(_tasks)
