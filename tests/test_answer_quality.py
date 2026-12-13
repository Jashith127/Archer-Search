"""AI Mode context and ranking, and the upcoming-film panel."""
from datetime import date

from archer import facts
from archer.ai_service import ANSWER_PROMPT, authority, ranked_evidence
from archer.evidence import add
from archer.sources import products, watch
from archer.sources.wiki import _release, release_state


def test_buy_subject_names_the_product():
    assert products.buy_subject("is the pixel 10 worth buying?") == "pixel 10"
    assert products.buy_subject("Should I buy the iPhone 17 Pro in 2026") == "iphone 17 pro"
    assert products.buy_subject("how much is the sony wh-1000xm6") == "sony wh-1000xm6"
    assert products.buy_subject("galaxy s25 ultra review") == "galaxy s25 ultra"
    assert products.buy_subject("is it worth it") == ""
    assert products.buy_subject("is this worth buying") == ""
    assert products.buy_subject("why is the sky blue") == ""


def test_authority_ranks_publications_over_blogs():
    assert authority("www.gsmarena.com") == 2
    assert authority("en.wikipedia.org") == 2
    assert authority("www.irs.gov") == 1
    assert authority("bestusefultips.com") == 0
    bundle = []
    add(bundle, "Pixel 10 review", "https://bestusefultips.com/pixel-10", "Pixel 10 review text")
    add(bundle, "Pixel 10 review", "https://www.gsmarena.com/pixel_10-review", "Pixel 10 review text")
    assert "gsmarena" in ranked_evidence(bundle, "pixel 10 review")[0].url


def test_prompt_carries_date_and_home_rules():
    assert "today" in ANSWER_PROMPT and "home country" in ANSWER_PROMPT
    assert "never em dashes" in ANSWER_PROMPT
    assert "—" not in ANSWER_PROMPT


def _claim(time, place=None, precision=11):
    claim = {"rank": "normal", "mainsnak": {"snaktype": "value",
             "datavalue": {"value": {"time": time, "precision": precision}}}}
    if place:
        claim["qualifiers"] = {"P291": [{"datavalue": {"value": {"id": place}}}]}
    return claim


def test_release_prefers_home_country_date():
    entity = {"claims": {"P577": [_claim("+2026-09-01T00:00:00Z", "Q38"),  # Venice premiere
                                   _claim("+2026-12-18T00:00:00Z", "Q668"),  # India
                                   _claim("+2026-12-17T00:00:00Z", "Q30")]}}
    assert _release(entity, "IN")["time"].startswith("+2026-12-18")
    assert _release(entity, "BR")["time"].startswith("+2026-09-01")  # no local date: the earliest


def test_release_state_upcoming_and_in_cinemas():
    today = date(2026, 12, 6)
    soon = release_state({"time": "+2026-12-18T00:00:00Z", "precision": 11}, today)
    assert soon["upcoming"] and soon["days"] == 12 and not soon["in_cinemas"]
    showing = release_state({"time": "+2026-11-20T00:00:00Z", "precision": 11}, today)
    assert not showing["upcoming"] and showing["in_cinemas"]
    old = release_state({"time": "+2021-10-22T00:00:00Z", "precision": 11}, today)
    assert not old["upcoming"] and not old["in_cinemas"]


def test_releasing_tile_counts_down():
    tile = facts.shape({"label": "Releasing", "value": "18 December 2026", "sub": ""}, date(2026, 12, 6))
    assert tile["shape"] == "when" and tile["year"] == "18 Dec" and tile["ago"] == "In 12 days"
    assert tile["detail"] == "Friday, 2026"
    later = facts.shape({"label": "Releasing", "value": "March 2027", "sub": ""}, date(2026, 12, 6))
    assert later["year"] == "Mar 2027" and later["ago"] == "In 3 months"


def test_tickets_by_country():
    india = watch.tickets("IN", "Dune: Part Three")
    assert [s["name"] for s in india["sites"]][0] == "BookMyShow"
    assert "Dune%3A+Part+Three+showtimes" in india["showtimes"]
    assert "Dune" in watch.tickets("US", "Dune")["sites"][0]["url"]
    assert watch.tickets("BR", "Dune")["sites"] == []


def test_cards_rank_first_and_take_label_is_not_doubled():
    from archer.ai_service import validate_block
    bundle = []
    for i in range(12):
        add(bundle, f"Pixel 10 review {i}", f"https://www.gsmarena.com/pixel-{i}", "Pixel 10 review text")
    card = add(bundle, "Archer product card · Pixel 10", "", '{"name": "Pixel 10"}', kind="card")
    assert ranked_evidence(bundle, "is the pixel 10 worth buying")[0] is card
    block = validate_block({"kind": "inference", "text": "Archer's take: buy it on discount.",
                            "citations": [bundle[0].id]}, bundle)
    assert block["text"] == "buy it on discount."


def test_comparison_keeps_pinned_sources_and_version_match():
    from archer.ai_service import useful_evidence
    from archer.evidence import Evidence
    old = Evidence("S1", "Pixel 9 review", "https://gsmarena.com/9", "Review of Pixel 9")
    new = Evidence("S2", "Pixel 10 review", "https://example.org/10", "Review of Pixel 10")
    other = Evidence("S3", "Different name", "https://other.org", "Unrelated heading")
    assert ranked_evidence([old, new], "pixel 10 review")[0] is new
    assert set(e.id for e in useful_evidence([old, new, other], "pixel 10 review", ["S1", "S3"])[:2]) == {"S1", "S3"}


def test_late_passage_reaches_answer_context():
    from archer.ai_service import relevant_passage
    page = "Contents and introduction. " * 100 + "Use Ultra Key and choose Key Color." + " Footer" * 200
    excerpt = relevant_passage(page, "ultra key color", 300)
    assert "Ultra Key and choose Key Color" in excerpt and len(excerpt) <= 300


def test_answer_cache_distinguishes_identical_snippets_with_new_citations():
    from archer.ai_service import evidence_signature
    from archer.evidence import Evidence
    a = Evidence("S1", "Same", "https://a.example/", "Same excerpt")
    b = Evidence("S1", "Same", "https://b.example/", "Same excerpt")
    assert evidence_signature([a]) != evidence_signature([b])
