"""Evidence that an answer can stand on: a recorded case where Archer's answer came out as a lone
"Archer's take" contradicting its own best source.

The case: "best green screen remover ai model that can run on 6gb vram". The results were mostly
YouTube videos. Reading a watch page returned only YouTube's footer ("About Press Copyright ...") yet
counted as a read, verified page; the video whose title answered the question ("CorridorKey in Under
6GB") stayed a search excerpt; and validation then dropped every sentence citing it (a summary on a
snippet alone, and "6 GB", a number only its title carried). Only the unchecked inference survived.
"""
import asyncio
import json
from types import SimpleNamespace

import pytest

from archer import fetcher
from archer.ai_service import AIService, covered, gap_queries, validate_block
from archer.ai_tools import Toolbox
from archer.evidence import Evidence, add

QUESTION = "best green screen remover ai model that can run on 6gb vram"

DESCRIPTION = ("A few days ago the HUGE YouTube channel Corridor Crew launched a video about how they created "
               "an AI to create the perfect chroma key. In this video I show how to run CorridorKey on a GPU "
               "with under 6GB of VRAM using the low memory settings.\nLinks below.")


def watch_page(description=DESCRIPTION):
    player = {"videoDetails": {"title": "x", "author": "Some Channel", "shortDescription": description}}
    return ('<html><head><meta name="title" content="Corridor Crew&#39;s PERFECT Chroma Key AI Model '
            '(CorridorKey) in Under 6GB"></head><body><div>About Press Copyright Contact us Creator '
            'Advertise Developers Terms Privacy Policy &amp; Safety</div><script>var ytInitialPlayerResponse = '
            + json.dumps(player) + ';"ownerChannelName":"Some Channel"</script></body></html>')


# ------------------------------------------------------------------ reading

def test_a_watch_page_is_read_as_its_description():
    text = fetcher.video_text(watch_page())
    assert text.startswith("Video: Corridor Crew's PERFECT Chroma Key AI Model (CorridorKey) in Under 6GB")
    assert "Channel: Some Channel" in text
    assert "under 6GB of VRAM" in text
    assert "About Press" not in text


def test_a_video_without_a_description_is_not_a_read_page():
    with pytest.raises(ValueError):
        fetcher.video_text(watch_page(description="Subscribe!"))


@pytest.mark.parametrize("url,expected", [
    ("https://www.youtube.com/watch?v=abc", True),
    ("https://m.youtube.com/watch?v=abc", True),
    ("https://youtu.be/abc", True),
    ("https://www.youtube.com/shorts/abc", True),
    ("https://www.youtube.com/@corridorcrew", False),
    ("https://example.com/watch?v=abc", False),
])
def test_is_video(url, expected):
    assert fetcher.is_video(url) is expected


def test_menus_and_footers_are_not_prose():
    footer = "\n".join(["About", "Press", "Copyright", "Contact us", "Creators", "Advertise", "Developers"] * 20)
    assert fetcher.prose_words(footer) < 40
    article = "CorridorKey separates the subject from a green screen using a trained network model.\n" * 6
    assert fetcher.prose_words(article) >= 40


def reader(pages):
    class Reader:
        async def read(self, url):
            if url not in pages:
                raise ValueError("Not enough readable text.")
            return pages[url]
    return Reader()


def toolbox(evidence, pages):
    box = Toolbox(None, None, reader(pages), None, evidence, lambda *a: None)
    box.question, box.depth, box.text_budget = QUESTION, "research", 2800
    return box


def test_a_failed_read_gives_its_slot_to_the_next_source():
    evidence = []
    footer = add(evidence, "How to remove green screen - YouTube", "https://www.youtube.com/watch?v=a", "excerpt")
    first = add(evidence, "RVM review", "https://example.com/rvm", "excerpt")
    second = add(evidence, "CorridorKey low VRAM", "https://example.org/ck", "excerpt")
    box = toolbox(evidence, {"https://example.com/rvm": "RVM text " * 50, "https://example.org/ck": "CK text " * 50})
    asyncio.run(box.read([footer.id, first.id, second.id], maximum=2, backfill=True))
    assert footer.verified is False and "could not be read" in footer.limitation
    assert first.verified and second.verified


def test_without_backfill_a_failed_read_still_uses_its_slot():
    evidence = []
    footer = add(evidence, "Video", "https://www.youtube.com/watch?v=a", "excerpt")
    first = add(evidence, "RVM review", "https://example.com/rvm", "excerpt")
    second = add(evidence, "CorridorKey", "https://example.org/ck", "excerpt")
    box = toolbox(evidence, {"https://example.com/rvm": "x " * 50, "https://example.org/ck": "y " * 50})
    asyncio.run(box.read([footer.id, first.id, second.id], maximum=2))
    assert first.verified and not second.verified


def test_a_read_video_is_labelled_as_its_description():
    evidence = []
    video = add(evidence, "CorridorKey in Under 6GB", "https://www.youtube.com/watch?v=b", "excerpt")
    box = toolbox(evidence, {"https://www.youtube.com/watch?v=b": fetcher.video_text(watch_page())})
    asyncio.run(box.read([video.id]))
    assert video.verified and video.kind == "page"
    assert "video description" in video.limitation


# ------------------------------------------------------------------ validation

def test_the_answer_from_the_videos_title_survives():
    evidence = [Evidence("S2", "Corridor Crew's PERFECT Chroma Key AI Model (CorridorKey) in Under 6GB",
                         "https://www.youtube.com/watch?v=b",
                         "A few days ago the HUGE YouTube channel Corridor Crew launched a video about how they "
                         "created an AI to create the perfect chroma key.")]
    block = validate_block({"kind": "summary", "text": "CorridorKey can run in under 6 GB of VRAM.",
                            "citations": ["S2"]}, evidence, first=True)
    assert block["kind"] == "summary" and block["basis"] == "excerpts"


def test_the_take_label_is_not_doubled_as_a_heading():
    evidence = [Evidence("S1", "t", "https://example.com/", "text", kind="page", verified=True)]
    block = validate_block({"kind": "inference", "heading": "Archer's take", "text": "Try RVM first."}, evidence)
    assert block["heading"] == ""


# ------------------------------------------------------------------ Balanced's gap search

def test_covered_needs_a_read_page_carrying_the_question():
    question = "can corridorkey run on 6gb vram"
    assert not covered([Evidence("S1", "CorridorKey 6gb vram", "https://a/", "corridorkey vram")], question)
    unrelated = Evidence("S1", "Chroma keying basics", "https://a/", "A green screen guide.", kind="page", verified=True)
    assert not covered([unrelated], question)
    page = Evidence("S2", "CorridorKey on 6GB", "https://b/", "CorridorKey can run with 6gb of vram.",
                    kind="page", verified=True)
    assert covered([unrelated, page], question)
    assert covered([Evidence("S3", "Forecast", "", "{}", kind="tool")], question)


def test_gap_queries():
    assert gap_queries("is corridorkey good", "is corridorkey good", 2026) == [("is corridorkey good", 2)]
    assert gap_queries("is it good on 6gb", "corridorkey", 2026) == [("is it good on 6gb", 1)]
    assert gap_queries("latest corridorkey release", "latest corridorkey release", 2026) == [
        ("latest corridorkey release 2026", 1)]
    assert gap_queries("   ", "x", 2026) == []


def test_comparison_retrieval_keeps_exact_versions_and_targets_a_missing_facet():
    from archer.ai_service import comparison_gap

    question = "deepseek v4 pro 0813 vs glm 5.3"
    evidence = [Evidence("S1", "DeepSeek V4 Pro", "", "coding results and API pricing", kind="page"),
                Evidence("S2", "GLM-5.3", "", "coding, API pricing and benchmark methodology", kind="page")]
    assert not covered(evidence, question)
    assert comparison_gap(evidence, question) == "deepseek v4 pro 0813 coding"
    evidence.append(Evidence("S3", "DeepSeek V4 Pro 0813", "", "coding results and benchmark methodology", kind="page"))
    assert comparison_gap(evidence, question) == "deepseek v4 pro 0813 API pricing per million tokens"


def test_gap_search_stops_after_one_follow_up():
    class Searx:
        async def search(self, q, category="general", page=1):
            await asyncio.sleep(0.01 if page == 1 else 0)  # the later query answers first
            return SimpleNamespace(results=[SimpleNamespace(title=f"{q} p{page}", url=f"https://e.com/{len(q)}/{page}",
                content="c", engines=["a"], date="", thumbnail="")])
    service = SimpleNamespace(searx=Searx())
    run = SimpleNamespace(question="latest corridorkey release", snapshot=SimpleNamespace(query="corridorkey"),
                          evidence=[])
    box = SimpleNamespace(searches=0)
    found = asyncio.run(AIService.gap_search(service, run, box))
    assert [e.title for e in found] == ["latest corridorkey release p1"]
    assert box.searches == 1
    assert asyncio.run(AIService.gap_search(service, run, box)) == []  # its two searches are spent


def test_source_ids_typed_into_prose_become_citations_not_text():
    from archer.ai_service import validate_block
    from archer.evidence import add

    evidence = []
    add(evidence, "Episode guide", "https://example.com/guide", "The series premiered on October 13 with 8 episodes.", kind="page")
    block = validate_block({"kind": "summary", "text": "It premiered on October 13 with 8 episodes. [S1][S9]",
                            "citations": []}, evidence)
    assert block["text"] == "It premiered on October 13 with 8 episodes."
    assert block["citations"] == ["S1"]  # an id that was never sent is dropped, not cited


def test_a_terse_follow_up_is_searched_with_its_subject():
    from archer.ai_service import standalone

    assert standalone("ep 3?", "vision quest episodes") == "vision quest episodes episode 3"
    assert standalone("and the price?", "pixel 10 pro") == "pixel 10 pro and the price"
    assert standalone("how long does the battery last", "pixel 10 pro") == "how long does the battery last"
    assert standalone("vision quest", "vision quest") == "vision quest"


def test_words_typed_apart_match_a_title_written_as_one():
    # "vision quest" typed, "VisionQuest" written: the dog list (which happens to say "bounty" and
    # "Quest") was read first and the series' own pages were never opened.
    from archer.ai_service import ranked_evidence, useful_evidence
    from archer.quality import topical_fit
    question = "who is the bounty setter in vision quest"
    evidence = []
    add(evidence, "List of individual dogs - Wikipedia", "https://en.wikipedia.org/wiki/List_of_individual_dogs",
        "a bounty of $10,000 was offered. My Quest to Find Air Bud")
    add(evidence, "VisionQuest Episode 2 Review: Ultron's Advice Has a Brutal Price",
        "https://maryandblake.com/visionquest-episode-2-review", "Todd Stashwick is tremendous as Paladin, hired for the bounty.")
    assert ranked_evidence(evidence, question)[0].url.startswith("https://maryandblake.com")
    assert any(e.url.startswith("https://maryandblake.com") for e in useful_evidence(evidence, question))
    page = SimpleNamespace(url="https://maryandblake.com/visionquest-episode-2-review", title="VisionQuest Episode 2 Review")
    assert topical_fit("vision quest", page) == 1.0


def test_card_sources_read_as_words_in_the_source_list():
    import json
    from archer.evidence import Evidence, preview
    entity = Evidence("S1", "Archer entity card", "https://en.wikipedia.org/wiki/VisionQuest", json.dumps(
        {"title": "VisionQuest", "description": "2026 Marvel Studios television miniseries", "extract": "VisionQuest is an American miniseries."}), kind="card")
    shown = preview(entity)
    assert shown["title"] == "Wikipedia summary · VisionQuest"
    assert shown["text"].startswith("2026 Marvel Studios television miniseries. VisionQuest is") and "{" not in shown["text"]
    facts = Evidence("S2", "Wikidata facts · VisionQuest", "https://www.wikidata.org/wiki/Q1", json.dumps(
        {"title": "VisionQuest", "qid": "Q1", "tiles": [{"label": "Aired", "value": "2026–2026"}, {"label": "Episodes", "value": 8}],
         "cast": [{"name": "Paul Bettany", "role": "Vision"}]}), kind="card")
    shown = preview(facts)
    assert shown["title"] == "Wikidata facts · VisionQuest"
    assert "Aired: 2026–2026" in shown["text"] and "Episodes: 8" in shown["text"] and "Paul Bettany" in shown["text"]
    assert "{" not in shown["text"] and "Q1" not in shown["text"]
    weather = Evidence("S3", "Archer weather card", "https://open-meteo.com/", json.dumps({"place": "Pune", "temp": 24.5}), kind="card")
    assert preview(weather)["title"] == "Weather card" and preview(weather)["text"] == "Place: Pune · Temp: 24.5"
    assert preview(entity)["text"] and entity.text.startswith("{")  # the model still gets the data


def test_an_empty_card_shows_no_raw_data():
    import json
    from archer.evidence import Evidence, preview
    empty = Evidence("S2", "Wikidata facts · X", "https://www.wikidata.org/wiki/Q9", json.dumps(
        {"title": "X", "qid": "Q9", "tiles": [], "facts": [], "cast": [], "watch": None}), kind="card")
    assert preview(empty)["text"] == ""
