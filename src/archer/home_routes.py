"""Home page shortcuts API. Changes need the same-origin session guard as other settings."""
import asyncio
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from archer import shortcuts
from archer.ai_routes import guard, service as ai_service

router = APIRouter(prefix="/api/home")


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["add", "edit", "remove"]
    index: int | None = Field(default=None, ge=0, le=shortcuts.MAX - 1)
    name: str = Field(default="", max_length=48)
    url: str = Field(default="", max_length=2048)


def _reason(exc: ValueError) -> str:
    """One readable sentence from a validation or shortcut error, never Pydantic's full report."""
    errors = getattr(exc, "errors", None)
    if callable(errors):
        try:
            return str(errors()[0]["msg"]).removeprefix("Value error, ")
        except (IndexError, KeyError, TypeError):
            pass
    return str(exc) or "Check the shortcut and try again."


@router.get("/shortcuts")
async def read_shortcuts(request: Request):
    items = await asyncio.to_thread(shortcuts.load, ai_service(request).directory)
    return JSONResponse({"shortcuts": shortcuts.present(items)}, headers={"Cache-Control": "no-store"})


@router.post("/shortcuts")
async def change_shortcuts(request: Request, body: Change):
    ai = ai_service(request)
    guard(request, ai)
    directory = ai.directory
    try:
        if body.action == "add":
            items = await asyncio.to_thread(shortcuts.add, directory, body.name, body.url)
        elif body.action == "edit":
            if body.index is None:
                raise ValueError("That shortcut is no longer there.")
            items = await asyncio.to_thread(shortcuts.change, directory, body.index, body.name, body.url)
        else:
            if body.index is None:
                raise ValueError("That shortcut is no longer there.")
            items = await asyncio.to_thread(shortcuts.remove, directory, body.index)
    except ValueError as exc:
        raise HTTPException(400, _reason(exc)) from exc
    except OSError as exc:
        raise HTTPException(500, "Archer couldn't save the shortcuts.") from exc
    return JSONResponse({"shortcuts": shortcuts.present(items)}, headers={"Cache-Control": "no-store"})
