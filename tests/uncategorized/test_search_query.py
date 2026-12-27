"""Tests for research query entity extraction (src/search/query.py)."""

from src.search.query import _extract_entities


def test_extracts_full_four_digit_year():
    # Regression: the year pattern used a capturing group `(19|20)`, so
    # re.findall returned just the century ("20") instead of the full year.
    entities = _extract_entities("What happened to OpenAI in 2024")
    assert "2024" in entities["dates"]
    assert "20" not in entities["dates"]


def test_extracts_multiple_years():
    entities = _extract_entities("Compare revenue in 1999 and 2008")
    assert entities["dates"] == ["1999", "2008"]


def test_no_false_year_from_other_numbers():
    entities = _extract_entities("Top 50 albums of all time")
    assert entities["dates"] == []


def test_split_multi_part_does_not_split_on_and_or():
    from services.search.query import _split_multi_part

    assert _split_multi_part("salt and pepper") == ["salt and pepper"]
    assert _split_multi_part("Trinidad and Tobago") == ["Trinidad and Tobago"]
    assert _split_multi_part("cats or dogs") == ["cats or dogs"]
    assert _split_multi_part("cats; dogs") == ["cats", "dogs"]


def test_enhance_query_returns_query_unchanged_without_boosts():
    from services.search.query import build_enhanced_query, enhance_query

    assert enhance_query("who is Ada Lovelace") == ("who is Ada Lovelace", None)
    assert enhance_query("  salt and pepper  ") == ("salt and pepper", None)
    assert "OR (person)" not in enhance_query("who is Bob")[0]
    assert build_enhanced_query("latest Python news", "day") == "latest Python news"
    assert "after:" not in build_enhanced_query("cats", "week")


def test_enhance_query_extracts_site_token():
    from services.search.query import build_enhanced_query, enhance_query

    assert enhance_query("cats site:example.com") == ("cats", "example.com")
    assert enhance_query("site:example.com cats") == ("cats", "example.com")
    assert build_enhanced_query("cats site:example.com", "day") == "cats"
