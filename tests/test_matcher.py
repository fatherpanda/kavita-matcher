"""Deterministic ranker tests."""
from src import matcher as mt


def _media(media_factory, **kw):
    return media_factory(**kw)


def test_exact_title_match_scores_high(media_factory):
    m = _media(media_factory, id=1, romaji="Shingeki no Kyojin", english="Attack on Titan",
               native="進撃の巨人", synonyms=["진격의 거인"])
    cand = mt.score_candidate(m, "Shingeki no Kyojin")
    assert cand.breakdown["exact"] == mt.W_EXACT
    assert cand.score >= 100  # exact + fuzzy + meta


def test_exact_synonym_match(media_factory):
    m = _media(media_factory, id=1, romaji="Some Romaji Title", synonyms=["진격의 거인"])
    cand = mt.score_candidate(m, "진격의 거인")
    assert cand.breakdown["exact"] == mt.W_EXACT


def test_fuzzy_similarity(media_factory):
    m = _media(media_factory, id=1, romaji="Shingeki no Kyojin")
    cand = mt.score_candidate(m, "Shingeki no Kyojin!")  # punctuation-only diff
    assert cand.score >= mt.W_EXACT  # normalization ignores punctuation


def test_author_bonus(media_factory, staff_factory):
    staff = staff_factory("Story")
    # rename person to match author
    staff["edges"][0]["node"]["name"]["full"] = "Chugong"
    m = _media(media_factory, id=1, romaji="Solo Leveling", staff=staff)
    with_a = mt.score_candidate(m, "Solo Leveling", author="Chugong")
    without = mt.score_candidate(m, "Solo Leveling", author="")
    assert with_a.breakdown["author"] == mt.W_AUTHOR
    assert with_a.score > without.score


def test_margin_rule_not_matched(media_factory):
    a = _media(media_factory, id=1, romaji="Tower of God")
    b = _media(media_factory, id=2, romaji="Tower of God", country="KR")
    status, ranked, margin = mt.rank([a, b], "Tower of God")
    assert ranked[0].score >= mt.MATCHED_THRESHOLD
    assert margin < mt.MATCHED_MARGIN
    assert status != "MATCHED"


def test_matched_requires_margin(media_factory):
    a = _media(media_factory, id=1, romaji="Solo Leveling", country="KR", year=2020)
    b = _media(media_factory, id=2, romaji="Unrelated Thing", year=1999)
    status, ranked, margin = mt.rank([a, b], "Solo Leveling")
    assert status == "MATCHED"
    assert margin >= mt.MATCHED_MARGIN


def test_review_threshold(media_factory):
    a = _media(media_factory, id=1, romaji="Something Else Entirely")
    status, ranked, margin = mt.rank([a], "Solo Leveling")
    assert status == "UNMATCHED"


def test_override_lookup():
    overrides = {"나혼자만 레벨업": 123, "Some Folder": 456}
    assert mt.check_override(overrides, "나혼자만 레벨업", "나혼자만 레벨업") == 123
    assert mt.check_override(overrides, "Other", "나혼자만 레벨업") == 123
    assert mt.check_override(overrides, "Missing", "Missing") is None


def test_build_queries_order():
    qs = mt.build_queries("title (완결)", author="author")
    assert qs[0] == "title (완결)"
    assert any(q.startswith("author ") for q in qs)


def test_build_queries_strips_suffix():
    qs = mt.build_queries("Some Title Complete")
    assert any("Some Title" == q for q in qs)


def test_country_consistency_bonus(media_factory):
    # regression: _match_meta ignored countryOfOrigin (spec: year/format/country up to 15)
    m = _media(media_factory, id=1, romaji="Some Title", country="JP")
    with_country = mt.score_candidate(m, "Some Title", country="JP")
    without = mt.score_candidate(m, "Some Title")
    mismatch = mt.score_candidate(m, "Some Title", country="KR")
    assert with_country.score > without.score
    assert mismatch.score == without.score


def test_meta_capped_at_15(media_factory):
    m = _media(media_factory, id=1, romaji="X", country="JP", year=2020)
    cand = mt.score_candidate(m, "X", year=2020, country="JP")
    assert cand.breakdown["meta"] <= mt.W_META


def test_country_from_hint():
    assert mt.country_from_hint("KR") == "KR"
    assert mt.country_from_hint("jp") == "JP"
    assert mt.country_from_hint("JA") == "JP"
    assert mt.country_from_hint("EN") is None  # ambiguous, no bonus
    assert mt.country_from_hint("") is None