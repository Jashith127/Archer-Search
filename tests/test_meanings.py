"""Ambiguous names: the panel follows what the web results say people mean, with the rest as chips. All mocked."""

from tidbit_test_helper import loaded_search
import httpx
import pytest
from fastapi.testclient import TestClient

from archer.app import app
from archer.config import settings
from archer.query import classify
from archer.searxng import SearXNG
from archer.sources import wiki

from test_heroes import BASE, EMPTY_SEARCH, item

# title -> (qid, P31, description)
PAGES = {
    "Dune": ("Q1", "Q35666", "Hill of loose sand built by aeolian processes"),
    "Dune (2021 film)": ("Q2", "Q11424", "2021 film by Denis Villeneuve"),
    "Archery": ("Q3", "Q31629", "Using a bow to shoot arrows"),
    "Archer (2009 TV series)": ("Q4", "Q5398426", "American adult animated sitcom"),
    "Apple": ("Q5", "Q89", "Edible fruit"),
    "Apple Inc.": ("Q6", "Q4830453", "American technology company"),
}
BY_QID = {qid: (title, p31) for title, (qid, p31, _) in PAGES.items()}
REDIRECTS = {"archer": "Archery", "dune": "Dune", "apple": "Apple"}
SEARCH = {"archer TV series": "Archer (2009 TV series)"}


def wp(title):
    return "https://en.wikipedia.org/wiki/" + title.replace(" ", "_")


def result(url, title):
    return {"url": url, "title": title, "content": title, "engine": "duckduckgo", "engines": ["duckduckgo"]}


WEB = {
    "dune": [result(wp("Dune (2021 film)"), "Dune (2021 film) - Wikipedia"), result(wp("Dune"), "Dune - Wikipedia")],
    "ARCHER": [result(wp("Archer (2009 TV series)"), "Archer (2009 TV series) - Wikipedia")],
    "archer show": [result("https://www.fxnetworks.com/shows/archer", "Official site")],
    "apple": [result("https://www.apple.com/in/", "Apple (India)"), result(wp("Apple"), "Apple - Wikipedia")],
}


def page(title):
    qid, _, desc = PAGES[title]
    return {"title": title, "fullurl": wp(title), "description": desc, "extract": desc + ".", "pageprops": {"wikibase_item": qid}}


def upstream(request: httpx.Request) -> httpx.Response:
    p = request.url.params
    if request.url.host == "en.wikipedia.org":
        asked = p.get("titles") or ""
        title = REDIRECTS.get(asked.lower(), asked) if asked else SEARCH.get(p.get("gsrsearch", ""), "")
        return httpx.Response(200, json={"query": {"pages": [page(title)] if title in PAGES else [{"title": asked, "missing": True}]}})
    if request.url.host == "www.wikidata.org":
        if p.get("list") == "search":
            assert "P856=https://www.apple.com/" in p["srsearch"]
            return httpx.Response(200, json={"query": {"search": [{"title": "Q6"}]}})
        if p.get("props") == "sitelinks":
            return httpx.Response(200, json={"entities": {"Q6": {"sitelinks": {"enwiki": {"title": "Apple Inc."}}}}})
        if p.get("props", "").startswith("claims"):
            return httpx.Response(200, json={"entities": {p["ids"]: {"claims": {"P31": [item(BY_QID[p["ids"]][1])]}}}})
        return httpx.Response(200, json={"entities": {}})
    return httpx.Response(404)


@pytest.fixture
def client():
    wiki._entity_cache._data.clear()

    def searx(request):
        return httpx.Response(200, json={**EMPTY_SEARCH, "results": WEB.get(request.url.params.get("q"), [])})

    with TestClient(app, base_url=BASE) as c:
        app.state.searx = SearXNG(httpx.AsyncClient(base_url=settings.searxng_url, transport=httpx.MockTransport(searx)))
        app.state.ext = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        yield c


def hero_title(html):
    # The full Wikipedia title (the heading shows it without "(film)"; see app._display_title).
    return html.split('class="hero-title" title="')[1].split('"')[0]


def test_kind_words_become_a_hint():
    q = classify("archer show", "inr")
    assert (q.entity_candidate, q.entity_hint) == ("archer", ("tv", "TV series"))
    assert classify("dune movie", "inr").entity_hint == ("film", "film")
    assert classify("show me the money", "inr").entity_hint is None


def test_web_results_pick_the_film_over_the_landform(client):
    html = loaded_search(client, params={"q": "dune"}).text
    assert hero_title(html) == "Dune (2021 film)" and "hero-entity--film" in html
    assert html.index('class="hero-meanings"') < html.index('</header>', html.index('class="hero-meanings"')) < html.index('class="hero hero-entity entity-tidbit')
    meanings = html.split('class="hero-meanings"')[1].split("</nav>")[0]
    assert "about=Dune&" in meanings.replace('"', "&") and "Hill of loose sand" in meanings


def test_redirect_to_archery_loses_to_the_series_people_search_for(client):
    assert hero_title(loaded_search(client, params={"q": "ARCHER"}).text) == "Archer (2009 TV series)"


def test_show_hint_finds_the_series_without_web_help(client):
    html = loaded_search(client, params={"q": "archer show"}).text
    assert hero_title(html) == "Archer (2009 TV series)" and "hero-entity--tv" in html


def test_brand_site_ranked_first_means_the_company(client):
    html = loaded_search(client, params={"q": "apple"}).text
    assert hero_title(html) == "Apple Inc." and "hero-entity--org" in html
    assert "Edible fruit" in html.split('class="hero-meanings"')[1]


def test_a_meaning_chip_pins_that_article(client):
    html = loaded_search(client, params={"q": "dune", "about": "Dune"}).text
    assert hero_title(html) == "Dune"
    assert "about=Dune+%282021+film%29" in html   # and the film is one click away


def test_quick_answer_has_a_centred_label_not_a_badge(client):
    def searx(request):
        return httpx.Response(200, json={**EMPTY_SEARCH, "answers": [
            {"engine": "duckduckgo", "answer": "Archer is an American adult animated sitcom created by Adam Reed.",
             "url": "https://en.wikipedia.org/wiki/Archer"}]})
    app.state.searx = SearXNG(httpx.AsyncClient(base_url=settings.searxng_url, transport=httpx.MockTransport(searx)))
    html = loaded_search(client, params={"q": "what does archer mean in tv"}).text
    answer = html.split('class="hero hero-answer"')[1].split("</section>")[0]
    assert '<p class="answer-label">Quick answer</p>' in answer and "hero-badge" not in answer


def test_results_go_out_before_a_slow_panel(client):
    """Wikipedia answering slowly holds back only the panel: the results arrive first with a
    placeholder in its place, and the panel follows in a late block that archer.js moves there."""
    import asyncio

    async def slow(request):
        if request.url.host in ("en.wikipedia.org", "www.wikidata.org"):
            await asyncio.sleep(0.5)
        return upstream(request)

    app.state.ext = httpx.AsyncClient(transport=httpx.MockTransport(slow))
    initial = client.get("/search", params={"q": "dune"}).text
    assert initial.endswith("</html>\n")
    import json, re
    key = re.search(r'data-tidbit-run="([^"]+)"', initial).group(1)
    response = client.get("/api/tidbit/" + key)
    events = [json.loads(line) for line in response.text.splitlines()]
    assert any(event["event"] == "partial" for event in events)
    html = initial + next(event["html"] for event in events if event["event"] == "complete")
    main, late = html.split("</main>")
    assert 'data-late-slot="hero"' in main and "Dune (2021 film)" not in main.split('data-late-slot="hero"')[0]
    assert 'data-late="hero"' in late and "2021 film by Denis Villeneuve" in late
    # The late rows have places where a fast search draws them, not after the last result.
    results = main.split('class="results"')[1]
    assert results.index('data-late-slot="works"') < results.index('class="result')
    assert "data-late-rest" not in html


def test_a_destination_row_needs_the_top_result_to_be_the_named_front_page():
    from archer import views
    from archer.searxng import _to_result

    def target(q, url, title="Title"):
        found = views.navigation_target(q, [_to_result({"url": url, "title": title})])
        return found and found["title"]

    assert target("chatgpt", "https://chatgpt.com/", "ChatGPT") == "ChatGPT"
    assert target("GitHub", "https://github.com/", "GitHub · Build software") == "GitHub"
    assert target("netflix", "https://www.netflix.com/") == "Netflix"
    assert target("chatgpt api pricing", "https://chatgpt.com/") is None  # extra words
    assert target("chatgpt", "https://chatgpt.com/pricing") is None  # a deeper page
    assert target("deepseek", "https://platform.deepseek.com/") is None  # a subdomain
    assert target("mercedes", "https://www.mercedes-benz.com/") is None  # not the whole name


def test_a_song_beats_a_same_named_series_only_on_enough_music_evidence():
    from archer import views
    from archer.query import classify
    from archer.searxng import _to_result

    wp = "https://en.wikipedia.org/wiki/"
    series = [(wp + "Californication_(TV_series)", "Californication (TV series)"),
              ("https://www.imdb.com/title/tt0904208/", "Californication (TV Series)")]
    album = (wp + "Californication_(album)", "Californication (album)")
    lyrics = ("https://genius.com/x", "Red Hot Chili Peppers - Californication Lyrics | Genius")
    video = ("https://www.youtube.com/watch?v=YlUKcNNmywk", "Californication - YouTube")

    def card(pages):
        hero = views.Hero("entity", {"kind": "tv", "title": "Californication (TV series)"})
        results = [_to_result({"url": u, "title": t}) for u, t in pages]
        return views._music_choice(classify("californication"), hero, results)

    song = card([*series, album, lyrics, video])
    assert song.kind == "song" and song.data["other"] == "Californication (TV series)"
    assert card([*series, lyrics, video]).kind == "entity"  # no album of that name
    assert card([*series, album, lyrics]).kind == "entity"  # nothing to play
    screen = [("https://tv.apple.com/us/show/x", "Californication"), ("https://www.netflix.com/title/1", "Californication")]
    kept = card([*series, *screen, album, lyrics, video])  # mostly screen sites: series stays, song offered
    assert kept.kind == "entity" and kept.data["others"][0]["title"] == "Californication (song)"
