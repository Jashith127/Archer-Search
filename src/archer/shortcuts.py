"""Home page shortcuts: up to eight site tiles kept on this computer.

Stored in data/shortcuts.json as name and URL. The subject dot mark (marks.py) is derived when
presenting them, so a tile never needs a picture of its own when the favicon is missing.
"""
import json
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from archer import marks

MAX = 8
FILE = "shortcuts.json"


class Shortcut(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)

    name: str = Field(default="", max_length=48)
    url: str = Field(min_length=1, max_length=2048)

    @field_validator("url", mode="before")
    @classmethod
    def _address(cls, value):
        if not isinstance(value, str):
            return value
        value = value.strip()
        if not value:
            raise ValueError("Enter a web address, like example.com.")
        if "://" not in value:
            value = "https://" + value
        try:
            parts = urlsplit(value)
            port = parts.port
        except ValueError as exc:
            raise ValueError("Enter a web address, like example.com.") from exc
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname or any(c in value for c in "\r\n\t "):
            raise ValueError("Enter a web address, like example.com.")
        if parts.username or parts.password:
            raise ValueError("Enter a web address without a username or password.")
        del port
        return value

    @field_validator("name", mode="before")
    @classmethod
    def _name(cls, value):
        return value.strip() if isinstance(value, str) else value

    @property
    def host(self) -> str:
        return (urlsplit(self.url).hostname or "").lower()

    @property
    def label(self) -> str:
        if self.name:
            return self.name
        host = self.host
        return host[4:] if host.startswith("www.") else host


def load(directory: Path) -> list[Shortcut]:
    try:
        raw = json.loads((directory / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return []
    if not isinstance(raw, list):
        return []
    items = []
    for row in raw[:MAX]:
        try:
            items.append(Shortcut.model_validate(row))
        except ValueError:
            continue
    return items


def save(directory: Path, items: list[Shortcut]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    temp = directory / (FILE + ".tmp")
    try:
        temp.write_text(json.dumps([item.model_dump() for item in items]), encoding="utf-8")
        temp.replace(directory / FILE)
    finally:
        temp.unlink(missing_ok=True)


def present(items: list[Shortcut]) -> list[dict]:
    return [{"name": item.label, "url": item.url, "host": item.host,
             "hue": marks.hue(item.label), "dots": marks.dots(item.label)} for item in items]


def add(directory: Path, name: str, url: str) -> list[Shortcut]:
    items = load(directory)
    if len(items) >= MAX:
        raise ValueError(f"Home holds {MAX} shortcuts. Remove one first.")
    item = Shortcut.model_validate({"name": name, "url": url})
    items.append(item)
    save(directory, items)
    return items


def change(directory: Path, index: int, name: str, url: str) -> list[Shortcut]:
    items = load(directory)
    if not 0 <= index < len(items):
        raise ValueError("That shortcut is no longer there.")
    items[index] = Shortcut.model_validate({"name": name, "url": url})
    save(directory, items)
    return items


def remove(directory: Path, index: int) -> list[Shortcut]:
    items = load(directory)
    if not 0 <= index < len(items):
        raise ValueError("That shortcut is no longer there.")
    del items[index]
    save(directory, items)
    return items
