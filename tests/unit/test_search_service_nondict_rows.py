import asyncio

import services.search.service as svc_mod
from services.search.service import SearchService

def test_search_skips_non_dict_results(monkeypatch):
    # comprehensive_web_search aggregates external provider + cache results;
    # a malformed row (string/None) made the old loop call r.get and crash,
    # losing the whole search.
    def fake_search(query, max_pages=10, return_sources=False):
        results = [
            {"url": "https://a.com", "title": "A"},
            "junk-row",
            None,
            {"url": "https://b.com", "title": "B"},
        ]
        return ("", results)

    monkeypatch.setattr(svc_mod, "comprehensive_web_search", fake_search)
    svc = SearchService()
    res = asyncio.run(svc.search("anything"))
    assert [r.url for r in res.results] == ["https://a.com", "https://b.com"]
    assert res.total == 2


def test_row_search_skips_non_dict_results(monkeypatch):
    def fake_rows(query, count=None, time_filter=None):
        return [
            {"url": "https://a.com", "title": "A", "snippet": "sa", "age": "1d"},
            "junk-row",
            None,
            {"url": "https://b.com", "title": "B", "snippet": "sb", "age": "2d"},
        ]

    monkeypatch.setattr(svc_mod, "searxng_search_results", fake_rows)
    svc = SearchService(fetch_content=False)
    res = asyncio.run(svc.search("anything"))
    assert [r.url for r in res.results] == ["https://a.com", "https://b.com"]
    assert [r.snippet for r in res.results] == ["sa", "sb"]
    assert [r.age for r in res.results] == ["1d", "2d"]
    assert res.total == 2
