"""Song rescue and lyric matching use only mocked source results."""

import asyncio

import httpx

from archer.searxng import Result
from archer.sources import lyrics
from archer.views import _song_from_results


def _result(title: str, url: str, host: str) -> Result:
    return Result(title=title, url=url, host=host, crumbs=[], content="", engines=["duckduckgo"])


def test_lyrics_result_rescues_song_without_wikipedia_page():
    results = [
        _result("Travis Scott – Maria I'm Drunk Lyrics | Genius Lyrics",
                "https://genius.com/Travis-scott-maria-im-drunk-lyrics", "genius.com"),
        _result("Maria I'm Drunk - YouTube", "https://www.youtube.com/watch?v=abcdefghijk", "youtube.com"),
        _result("Maria I'm Drunk - Travis Scott", "https://open.spotify.com/track/1234567890ABCDEFGHIJKL", "open.spotify.com"),
    ]
    hero = _song_from_results("mariah im drunk", results)
    assert hero.kind == "song"
    assert hero.data["title"] == "Maria I'm Drunk"
    assert hero.data["artist"] == "Travis Scott"
    assert hero.data["video_id"] == "abcdefghijk"
    assert hero.data["spotify_id"] == "1234567890ABCDEFGHIJKL"
    assert _song_from_results("Mariah Carey", results) is None


def test_lyrics_lookup_prefers_matching_track_and_artist():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "lrclib.net"
        return httpx.Response(200, json=[
            {"id": 1, "trackName": "Lean On", "artistName": "Other Artist", "plainLyrics": "Wrong"},
            {"id": 2, "trackName": "Lean On", "artistName": "Major Lazer", "plainLyrics": "Line one\nLine two"},
        ])

    async def fetch():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await lyrics.lookup(client, "Lean On", "Major Lazer")

    lyrics._cache._data.clear()
    found = asyncio.run(fetch())
    assert found["text"] == "Line one\nLine two"
    assert found["url"] == "https://lrclib.net/tracks/2"


def test_spotify_track_found_from_search_results():
    from archer.searxng import Result
    from archer.views import spotify_from_results

    def r(url, title, content=""):
        return Result(title=title, url=url, host="open.spotify.com", crumbs=[], content=content, engines=["google"])
    results = [r("https://open.spotify.com/track/1111111111111111111111", "Blinding Lights (Remix) - song by Someone Else | Spotify"),
               r("https://open.spotify.com/intl-de/track/0VjIjW4GlUZAMYd2vXMi3b?si=x", "Blinding Lights - song and lyrics by The Weeknd | Spotify")]
    found = spotify_from_results(results, "Blinding Lights", "The Weeknd")
    assert found == {"embed": "https://open.spotify.com/embed/track/0VjIjW4GlUZAMYd2vXMi3b",
                     "url": "https://open.spotify.com/track/0VjIjW4GlUZAMYd2vXMi3b"}
    assert spotify_from_results(results, "Save Your Tears", "The Weeknd") is None
    assert spotify_from_results([r("https://open.spotify.com/search/blinding", "Blinding Lights - Spotify search")], "Blinding Lights") is None


def _track(title, artist, digit="1"):
    return _result(f"{title} - song and lyrics by {artist} | Spotify",
                   "https://open.spotify.com/track/" + digit * 22, "open.spotify.com")


def _video(title, digit="1"):
    return _result(title + " - YouTube", "https://www.youtube.com/watch?v=" + digit * 11, "youtube.com")


def test_song_ranks_artist_and_version_over_result_order():
    results = [
        _track("Lights (Remix)", "Nova"),
        _track("Lights", "Someone Else", "2"),
        _video("Someone Else - Lights (Official Video)"),
        _video("Nova - Lights (Slowed + Reverb)", "2"),
        _video("Nova - Lights (Official Music Video)", "3"),
        _track("Lights", "Nova", "3"),
    ]
    for query in ("lights by nova", "nova lights", "lights nova lyrics", "play nova lights"):
        song = _song_from_results(query, results).data
        assert song["spotify_id"] == "3" * 22
        assert song["video_id"] == "3" * 11
    assert _song_from_results("lights remix by nova", results).data["spotify_id"] == "1" * 22
    assert not _song_from_results("lights by nova", results[:4])


def test_official_video_and_non_latin_recordings_can_stand_alone():
    song = _song_from_results("夜曲", [_video("周杰倫 - 夜曲 (Official Music Video)")])
    assert song.data["artist"] == "周杰倫" and song.data["video_id"]
    assert not _song_from_results("夜曲", [_video("周杰倫 - 夜曲 (Live)")])
    assert _song_from_results("cancion", [_track("Canción", "Sol")]).data["title"] == "Canción"
    assert not _song_from_results("夜曲", [_track("晴天", "周杰倫")])


def test_spotify_does_not_borrow_evidence_from_snippets_or_albums():
    from archer.views import spotify_from_results

    wrong = _track("Lights", "Another Artist")
    wrong.content = "Nova Lights"
    album = _result("Lights - Album by Nova | Spotify", "https://open.spotify.com/album/" + "1" * 22,
                    "open.spotify.com")
    assert not spotify_from_results([wrong, album, _track("Lights (Acoustic)", "Nova")], "Lights", "Nova")
    assert spotify_from_results([album], "Lights", "Nova", "album")


def test_lyrics_refuse_other_artists_and_remixes():
    def handler(request):
        assert request.url.params["artist_name"] == "Nova"
        return httpx.Response(200, json=[
            {"trackName": "Lights", "artistName": "Wrong", "plainLyrics": "Wrong"},
            {"trackName": "Lights (Remix)", "artistName": "Nova", "plainLyrics": "Remix"},
        ])

    async def fetch():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await lyrics.lookup(client, "Lights", "Nova")

    assert asyncio.run(fetch()) == {}


def test_song_entity_reuses_search_track_without_mutating_wiki():
    from archer import views

    data = {"title": "Lights (Nova song)", "music_artist": "Nova", "player": None}
    filled = views._complete_song(views.Hero("entity", data), [_track("Lights", "Nova")])
    assert filled.data["player"]["sources"][0]["url"].endswith("1" * 22)
    assert data["player"] is None


def test_qualified_song_does_not_wait_for_wikipedia(monkeypatch):
    from archer import views
    from archer.searxng import SearchResponse

    async def blocked(*args):
        await asyncio.Event().wait()

    class Search:
        async def search(self, *args):
            return SearchResponse(results=[_track("Lights", "Nova")])

    monkeypatch.setattr(views, "_ai_model_or_entity", blocked)

    async def run():
        view = await asyncio.wait_for(views.build(Search(), None, "lights by nova", "all", 1, defer=True), 1)
        if view.pending:
            view = await asyncio.wait_for(view.pending, 1)
        assert view.hero.kind == "song"

    asyncio.run(run())


def test_apple_track_uses_recording_id_instead_of_album_id():
    apple = _result("Lights - Song by Nova - Apple Music", "https://music.apple.com/in/album/lights/123?i=456",
                    "music.apple.com")
    assert _song_from_results("lights song by nova", [apple]).data["apple_path"] == "in/song/456"
    apple.url = "https://music.apple.com/in/album/lights/123"
    assert _song_from_results("lights", [apple]) is None
