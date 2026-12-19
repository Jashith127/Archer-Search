"""Resolve recordings from search metadata without another network round trip."""

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from urllib.parse import parse_qs, quote_plus, urlsplit

from archer.searxng import Result

_SPOTIFY = re.compile(r"^https://open\.spotify\.com/(?:intl-[a-z]{2}(?:-[a-z]{2})?/)?(track|album)/([A-Za-z0-9]{22})(?:[/?#]|$)", re.I)
_SEP = r"\s+[-–—]\s+"
_CREDIT = re.compile(_SEP + r"(?:song(?: and lyrics)?|single|album|track|ep) by ", re.I)
_LYRIC = re.compile(r"(.+?)" + _SEP + r'["“]?(.+?)["”]?\s+Lyrics(?:\s*[|–-].*)?$', re.I)
_OFFICIAL = re.compile(r"\b(?:official (?:music |lyric |lyrics )?(?:video|audio|visuali[sz]er)|official lyrics?)\b", re.I)
_VIDEO_LABEL = re.compile(r"\s*[\[(](?:audio|lyrics?|music video|lyric video|visuali[sz]er)[)\]]\s*$", re.I)
_VERSION = re.compile(r"\b(?:remix|mix|cover|live|acoustic|instrumental|karaoke|slowed|sped up|nightcore|reverb|edit|version|mashup|remaster(?:ed)?|unplugged|reprise|demo|tribute|reaction|tutorial)\b", re.I)
_INTENT = re.compile(r"^(?:play|listen to|lyrics (?:to|for|of)|song)\s+|\s+(?:lyrics|song|(?:official )?(?:music )?video|(?:on )?spotify|(?:on )?apple music)$", re.I)
_FEATURE = re.compile(r"\s+[\[(]?(?:feat(?:uring)?|ft)\.?\s+[^)\]]+[)\]]?", re.I)


def key(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", value.casefold()) if c.isalnum())


def title_key(value: str) -> str:
    # Never strip a version label inside a featured-artist credit.
    return key(value if _VERSION.search(value) else _FEATURE.sub("", value))


def _lead(value: str) -> str:
    return key(re.split(r",\s+|\s+(?:feat\.?|ft\.?|&|x)\s+", value, flags=re.I)[0])


def same_artist(left: str, right: str) -> bool:
    return bool(key(left)) and (key(left) == key(right) or key(left) == _lead(right) or _lead(left) == key(right))


@dataclass(frozen=True)
class Recording:
    title: str
    artist: str
    source: str
    url: str
    rank: int = 0


def _strip_brand(text: str, brand: str) -> str:
    return re.sub(r"\s*[-–—|]\s*" + brand + r"\s*$", "", text, flags=re.I).strip()


def _spotify_credit(text: str) -> tuple[str, str] | None:
    text = _strip_brand(text, "Spotify")
    parts = _CREDIT.split(text, maxsplit=1)
    if len(parts) == 1:
        parts = re.split(_SEP, text)
        if len(parts) != 2:
            return None
    if len(parts) == 2 and all(parts):
        return parts[0], parts[1]


def spotify_from_results(results: list[Result], title: str, artist: str = "", kind: str = "track") -> dict | None:
    wanted = title_key(title)
    for result in results[:25]:
        match = _SPOTIFY.match(result.url)
        if not match or match[1] != kind:
            continue
        credit = _spotify_credit(result.title)
        if not credit or not wanted or title_key(credit[0]) != wanted:
            continue
        if artist and not same_artist(artist, credit[1]):
            continue
        path = f"{kind}/{match[2]}"
        return {"embed": f"https://open.spotify.com/embed/{path}", "url": f"https://open.spotify.com/{path}"}


def _video(result: Result) -> tuple[str, str] | None:
    if result.host not in ("youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"):
        return None
    parsed = urlsplit(result.url)
    if parsed.hostname == "youtu.be":
        video = parsed.path.strip("/")
    elif parsed.hostname in ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com") and parsed.path == "/watch":
        video = parse_qs(parsed.query).get("v", [""])[0]
    else:
        return None
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video):
        return None
    text = re.sub(r"\s*[-|–]\s*YouTube$", "", result.title, flags=re.I)
    text = _VIDEO_LABEL.sub("", text)
    text = re.sub(r"\(\s*\)|\[\s*\]", "", _OFFICIAL.sub("", text))
    return video, text.strip(" -|")


def video_for(results: list[Result], title: str, artist: str, *, allow_uncredited=True) -> str:
    best, score = "", 0
    for result in results[:25]:
        if not (video := _video(result)):
            continue
        ident, text = video
        parts = re.split(_SEP, text, maxsplit=1)
        credited = len(parts) == 2 and any(
            title_key(t) == title_key(title) and same_artist(a, artist)
            for a, t in (parts, parts[::-1])
        )
        if not credited and not (allow_uncredited and title_key(text) == title_key(title)):
            continue
        rank = 2 * int(credited) + 1 + int(bool(_OFFICIAL.search(result.title)))
        if rank > score:
            best, score = ident, rank
    return best


def _lyrics_credit(result: Result) -> tuple[str, str] | None:
    text = _strip_brand(result.title, r"(?:Genius(?: Lyrics)?|Musixmatch|AZLyrics(?:\.com)?)")
    if lyric := _LYRIC.fullmatch(text):
        return lyric[2], lyric[1]
    if lyric := re.fullmatch(r"(.+?)\s+lyrics\s+(?:by|[-–—])\s+(.+)", text, re.I):
        return lyric[1], lyric[2]


def _recordings(results):
    for rank, r in enumerate(results[:25]):
        if (page := _SPOTIFY.match(r.url)) and page[1] == "track":
            if credit := _spotify_credit(r.title):
                yield Recording(*credit, "spotify", r.url, rank)
        elif r.host in ("genius.com", "azlyrics.com", "musixmatch.com"):
            if credit := _lyrics_credit(r):
                yield Recording(*credit, "lyrics", r.url, rank)
        elif r.host == "music.apple.com" and _apple_path(r.url):
            text = re.sub(r"\s+on Apple Music$", "", _strip_brand(r.title, "Apple Music"), flags=re.I)
            if apple := re.fullmatch(r"(.+?)\s+[-–—]\s+(?:Song|Track) by (.+)", text, re.I):
                yield Recording(*apple.groups(), "apple", r.url, rank)
            elif apple := re.fullmatch(r"(?:[\"“])?(.+?)(?:[\"”])?\s+by\s+(.+)", text, re.I):
                yield Recording(*apple.groups(), "apple", r.url, rank)
        elif _OFFICIAL.search(r.title) and (video := _video(r)):
            parts = re.split(_SEP, video[1], maxsplit=1)
            if len(parts) == 2:
                yield Recording(parts[1], parts[0], "youtube", r.url, rank)


def _match(query: str, song: Recording) -> int:
    title, artist = title_key(song.title), key(song.artist)
    if not title or not artist:
        return 0
    cleaned = query.strip()
    while (stripped := _INTENT.sub("", cleaned).strip()) != cleaned:
        cleaned = stripped
    for text in (query, cleaned):
        wanted = key(text)
        for by in {artist, _lead(song.artist)}:
            if by and wanted in (by + title, title + by, title + "by" + by, title + "songby" + by,
                                 by + "song" + title):
                return 4
        if wanted == title:
            return 3 if text == query else 2
    # A single small spelling error is useful for distinctive names only.
    if len(title) >= 8 and not _VERSION.search(song.title + " " + query):
        # A typo in the title is safe to consider when the artist still matches exactly.
        for by in {artist, _lead(song.artist)} - {""}:
            for prefix, suffix in ((by, ""), ("", "by" + by), ("", by)):
                if wanted.startswith(prefix) and wanted.endswith(suffix):
                    fragment = wanted[len(prefix):len(wanted) - len(suffix)]
                    if _near_title(fragment, title):
                        return 2
        if _near_title(wanted, title):
            return 1
    return 0


def _near_title(wanted: str, title: str) -> bool:
    return abs(len(wanted) - len(title)) <= 1 and SequenceMatcher(None, wanted, title).ratio() >= .9


def _apple_path(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.hostname != "music.apple.com":
        return ""
    parts = parsed.path.strip("/").split("/")
    if len(parts) < 3 or not re.fullmatch("[a-z]{2}", parts[0]):
        return ""
    track = parts[-1] if parts[1] == "song" else parse_qs(parsed.query).get("i", [""])[0]
    return f"{parts[0]}/song/{track}" if re.fullmatch("[0-9]{1,20}", track) else ""


def resolve(query: str, results: list[Result]) -> dict | None:
    recordings = list(_recordings(results))
    candidates = [(score, s) for s in recordings if (score := _match(query, s))]
    if not candidates:
        return None

    def supporters(song):
        return [s for _, s in candidates if title_key(s.title) == title_key(song.title)
                and same_artist(s.artist, song.artist)]

    def priority(pair):
        score, song = pair
        evidence = supporters(song)
        sources = {s.source for s in evidence}
        # One vote per source, retaining its best organic position. A catalogue and
        # an independent lyric/video result are stronger than duplicate track pages.
        prominence = sum(1 / (3 + min(s.rank for s in evidence if s.source == source)) for source in sources)
        return score, prominence, len(sources), song.source in ("spotify", "apple"), -song.rank

    score, song = max(candidates, key=priority)
    title, artist = song.title, song.artist
    spotify = spotify_from_results(results, title, artist)
    supporting = supporters(song)
    if score == 1 and len({s.source for s in supporting}) < 2:
        return None
    apple = next((_apple_path(s.url) for s in supporting if s.source == "apple"), "")
    unambiguous = all(same_artist(artist, s.artist) for s in recordings if title_key(s.title) == title_key(title))
    video = video_for(results, title, artist, allow_uncredited=unambiguous and len(title_key(title)) >= 8)
    return {"title": title, "artist": artist,
            "apple_path": apple, "lyrics_url": next((s.url for s in supporting if s.source == "lyrics"), ""),
            "spotify_search": f"https://open.spotify.com/search/{quote_plus(title + ' ' + artist)}",
            "spotify_id": spotify["url"].split("/")[-1] if spotify else "", "video_id": video,
            "video_url": f"https://www.youtube.com/watch?v={video}" if video else ""}


def strong_evidence(song: dict, results: list[Result]) -> bool:
    """A matching catalogue entry and independent corroboration near the top of the results."""
    matching = [s for s in _recordings(results[:10]) if title_key(s.title) == title_key(song["title"])
                and same_artist(s.artist, song["artist"])]
    sources = {s.source for s in matching}
    return len(sources) >= 2 and any(s.source in ("spotify", "apple") and s.rank < 5 for s in matching)


def explicit(query: str, data: dict) -> bool:
    """Only bypass competing meanings for a qualified, playable match."""
    song = Recording(data["title"], data["artist"], "", "")
    score = _match(query, song)
    return bool((data["spotify_id"] or data["video_id"] or data["apple_path"]) and
                (score == 4 or (score == 2 and key(query) != title_key(song.title))))
