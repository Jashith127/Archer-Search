"""Small, on-demand LRCLIB lookup for song panels."""

import re

import httpx

from archer.music import key as artist_key, same_artist, title_key
from archer.sources import TTLCache

_cache = TTLCache(ttl=3600)
_PAREN = re.compile(r"\s*\([^)]*(?:song|single|album)[^)]*\)$", re.I)
_TIMESTAMP = re.compile(r"^\[(?:\d{1,2}:)?\d{1,2}:\d{2}(?:\.\d+)?\]\s*")


def clean_title(title: str) -> str:
    return _PAREN.sub("", title).strip()


def _plain(record: dict) -> str:
    plain = record.get("plainLyrics") or ""
    if not plain and record.get("syncedLyrics"):
        plain = "\n".join(_TIMESTAMP.sub("", line) for line in record["syncedLyrics"].splitlines())
    return plain.strip()[:16000]


async def lookup(client: httpx.AsyncClient, title: str, artist: str = "") -> dict:
    title = clean_title(title)[:100]
    artist = artist[:100]
    key = (title.casefold(), artist.casefold())
    if (hit := _cache.get(key)) is not None:
        return hit
    if len(title) < 2:
        return {}
    params = {"track_name": title}
    if artist:
        params["artist_name"] = artist
    resp = await client.get("https://lrclib.net/api/search", params=params, timeout=6)
    resp.raise_for_status()
    candidates = resp.json()
    if not isinstance(candidates, list):
        return {}
    wanted = title_key(title)
    matches = [r for r in candidates if isinstance(r, dict) and wanted
               and title_key(r.get("trackName") or r.get("name") or "") == wanted
               and (not artist or same_artist(artist, r.get("artistName") or "")) and _plain(r)]
    best = max(matches, key=lambda r: artist_key(r.get("artistName") or "") == artist_key(artist), default=None)
    if not best:
        return _cache.put(key, {})
    out = {"title": best.get("trackName") or best.get("name") or title,
           "artist": best.get("artistName") or "", "text": _plain(best),
           "url": f"https://lrclib.net/tracks/{best['id']}" if isinstance(best.get("id"), int) else "https://lrclib.net/"}
    return _cache.put(key, out)
