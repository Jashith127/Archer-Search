""""who is the bounty setter in vision quest": Archer answered "Ultron" on one blog's word.

Typed as two words, "vision quest" is Wikipedia's ritual; the series is VisionQuest, outside the top
five matches. So the panel and the AI never had the series article (where the answer is), and the
gap search's one entertainment blog became the headline. Three fixes: the joined spelling the results
use picks the meaning (A), the AI reads the subject's Wikipedia article (B), and a summary resting on
one non-reference site says so (C).
"""
import asyncio
from types import SimpleNamespace

from archer import ai_service, views
from archer.ai_service import lone_site, validate_block
from archer.evidence import Evidence, add
from archer.quality import joined_spelling
from archer.query import classify
from archer.searxng import Result

QUESTION = "who is the bounty setter in vision quest"
TITLES = ["VisionQuest Episode 2 Review: Ultron's Advice Has a Brutal Price", "VisionQuest season 1 episode 7 recap",
          "Vision quest - Wikipedia", "Marvel's Visionquest: who is the Client?"]


def result(url, title):
    return Result(title, url, url.split("/")[2], [], "", ["a"])


def test_the_spelling_the_results_use():
    assert joined_spelling("vision quest", TITLES) == "VisionQuest"
    assert joined_spelling(QUESTION, TITLES) == "VisionQuest"
    assert joined_spelling("vision quest", TITLES[:1]) == ""          # once is not a pattern
    assert joined_spelling("vision quest", ["Vision quest - Wikipedia"] * 3) == ""


def test_the_results_spelling_picks_the_series_over_the_ritual(monkeypatch):
    looked = []
    async def lookup(ext, title, **kw):
        looked.append(title)
        kind = "tv" if title == "VisionQuest" else "concept"
        return {"title": title, "kind": kind, "description": "", "corrected": False}
    async def nothing(*a, **k):
        return None
    monkeypatch.setattr(views.wiki, "lookup", lookup)
    monkeypatch.setattr(views, "_racing_title", nothing)
    results = [result("https://maryandblake.com/visionquest-episode-2", TITLES[0]),
               result("https://readysteadycut.com/visionquest-7", TITLES[1]),
               result("https://en.wikipedia.org/wiki/Vision_quest", TITLES[2])]
    ritual = views.Hero("entity", {"title": "Vision quest", "kind": "concept", "description": "", "corrected": False})
    hero = asyncio.run(views._settle_meaning(None, classify("vision quest"), ritual, results))
    assert hero.data["title"] == "VisionQuest"
    assert hero.data["others"][0]["title"] == "Vision quest"


def test_the_ai_reads_the_subjects_wikipedia_article(monkeypatch):
    asked = []
    async def article_text(ext, title, chars=24000):
        asked.append(title)
        return {"title": "VisionQuest", "url": "https://en.wikipedia.org/wiki/VisionQuest",
                "text": "VisionQuest is an American television miniseries. " * 4 + "Virgil Horton, the Client, puts a bounty on Vision."}
    monkeypatch.setattr(ai_service.wiki, "article_text", article_text)
    evidence = []
    for title in TITLES[:2]:
        add(evidence, title, "https://example.com/" + str(len(evidence)), "A review of the episode.")
    run = SimpleNamespace(question=QUESTION, evidence=evidence, emit=lambda *a: None)
    service = SimpleNamespace(ext=None)
    asyncio.run(ai_service.AIService.subject_article(service, run))
    assert asked == ["VisionQuest"]
    page = evidence[-1]
    assert page.kind == "page" and page.verified and "Virgil Horton" in page.text
    asyncio.run(ai_service.AIService.subject_article(service, run))  # already read: no second request
    assert asked == ["VisionQuest"]


def test_the_article_is_read_even_when_the_panel_has_its_address(monkeypatch):
    """The panel is built from the article's summary and carries the article's url; that must not
    pass for having read the article, whose plot and cast hold the answer."""
    async def article_text(ext, title, chars=24000):
        return {"title": "VisionQuest", "url": "https://en.wikipedia.org/wiki/VisionQuest",
                "text": "VisionQuest is an American television miniseries. " * 4 + "He was Paladin's client, placing a bounty on Vision's head."}
    monkeypatch.setattr(ai_service.wiki, "article_text", article_text)
    evidence = []
    add(evidence, "Archer entity card", "https://en.wikipedia.org/wiki/VisionQuest", "2026 Marvel Studios television miniseries.", kind="card")
    for title in TITLES[:2]:
        add(evidence, title, "https://example.com/" + str(len(evidence)), "A review of the episode.")
    run = SimpleNamespace(question=QUESTION, evidence=evidence, emit=lambda *a: None)
    asyncio.run(ai_service.AIService.subject_article(SimpleNamespace(ext=None), run))
    page = evidence[-1]
    assert page.kind == "page" and "Paladin's client" in page.text and evidence[0].kind == "card"
    assert len({e.id for e in evidence}) == len(evidence)


def test_a_summary_on_one_blogs_word_says_whose_word_it_is():
    evidence = [Evidence("S1", "VisionQuest: the Client revealed", "https://thedirect.com/article/visionquest-client",
                         "The bounty setter is Ultron, revealed as the Client.", kind="page", verified=True),
                Evidence("S2", "VisionQuest", "https://en.wikipedia.org/wiki/VisionQuest",
                         "Virgil Horton, the Client, puts a bounty on Vision.", kind="page", verified=True),
                Evidence("S3", "DeepSeek pricing", "https://api-docs.deepseek.com/pricing", "Input costs 0.28 per million.", kind="page", verified=True)]
    block = validate_block({"kind": "summary", "text": "The bounty setter is Ultron.", "citations": ["S1"]}, evidence, first=True, question=QUESTION)
    assert block["basis"] == "single" and block["basis_source"] == "Thedirect"
    both = validate_block({"kind": "summary", "text": "The bounty setter is the Client.", "citations": ["S1", "S2"]}, evidence, first=True, question=QUESTION)
    assert both["basis"] == ""
    assert lone_site(["S2"], evidence, QUESTION) == ""                          # a reference work
    assert lone_site(["S3"], evidence, "deepseek api pricing") == ""            # the site the question names
    assert validate_block({"kind": "summary", "text": "Ultron.", "citations": ["S1"], "basis": "single", "basis_source": "x"},
                          evidence, first=True)["basis_source"] == ""            # never the model's to set
    assert lone_site(["S1"], evidence, "visionquest episode 7 recap") == ""    # only identities are flagged
