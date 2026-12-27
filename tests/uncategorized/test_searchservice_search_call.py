"""Regression: SearchService.search() must call the (synchronous)
comprehensive_web_search correctly and return structured results.

The wrapper previously did:

    raw_results = await comprehensive_web_search(
        query, max_results=10 * depth, fetch_content=fetch_content)

which is broken three ways:
  * comprehensive_web_search is a plain `def` (sync), so `await` on its return
    raised TypeError;
  * it accepts neither `max_results` nor `fetch_content` (the real knob is
    `max_pages`), so the call raised TypeError on binding before running;
  * it returns a context string (or a (context, sources) tuple), not the list
    of dicts the wrapper then iterates.

SearchService.search is exported via services/search/__init__.py and
services/__init__.py (with a usage example in its own docstring), so this is a
broken public API method. This test drives it with a stubbed search backend.
"""
import asyncio

from services.search import service as search_service
from services.search.service import SearchService, SearchResponse


def test_search_returns_structured_results(monkeypatch):
    calls = {}

    def fake_search(query, max_pages=3, return_sources=False, **kwargs):
        calls["query"] = query
        calls["max_pages"] = max_pages
        calls["return_sources"] = return_sources
        calls["kwargs"] = kwargs
        sources = [{"url": "https://example.com", "title": "Example"}]
        return ("context text", sources) if return_sources else "context text"

    monkeypatch.setattr(search_service, "comprehensive_web_search", fake_search)

    svc = SearchService(default_depth=2)
    resp = asyncio.run(svc.search("python async patterns"))

    assert isinstance(resp, SearchResponse)
    assert resp.total == 1
    assert resp.results[0].url == "https://example.com"
    assert resp.results[0].title == "Example"

    # Called with the real param (max_pages, not max_results) and asked for the
    # structured source list rather than the context string.
    assert calls["return_sources"] is True
    assert calls["max_pages"] == 5  # depth 2 -> 5 pages (1->3, 2->5, 3->10)
    assert "max_results" not in calls["kwargs"]
    assert "fetch_content" not in calls["kwargs"]


def test_fetch_content_method_is_not_shadowed_by_init_flag(monkeypatch):
    def fake_fetch(url, *args, **kwargs):
        return {"success": True, "content": "page body", "url": url}

    monkeypatch.setattr(search_service, "fetch_webpage_content", fake_fetch)

    svc = SearchService(fetch_content=False)
    # The bool init flag must not shadow the method (TypeError before fix).
    assert svc._fetch_content_enabled is False
    assert asyncio.run(svc.fetch_content("https://example.com")) == "page body"


def test_fetch_content_method_returns_none_for_non_dict(monkeypatch):
    monkeypatch.setattr(
        search_service, "fetch_webpage_content", lambda url: "raw string"
    )
    svc = SearchService()
    assert asyncio.run(svc.fetch_content("https://example.com")) is None


def test_search_without_fetch_content_uses_row_search(monkeypatch):
    calls = {}

    def fake_rows(query, count=None, time_filter=None):
        calls["query"] = query
        calls["count"] = count
        return [{
            "url": "https://example.com/a",
            "title": "A",
            "snippet": "the snippet",
            "age": "2026-01-02",
        }]

    def fail_comprehensive(*args, **kwargs):
        raise AssertionError("comprehensive path must not run when fetch_content=False")

    monkeypatch.setattr(search_service, "searxng_search_results", fake_rows)
    monkeypatch.setattr(search_service, "comprehensive_web_search", fail_comprehensive)

    svc = SearchService(fetch_content=False)
    resp = asyncio.run(svc.search("python async patterns", depth=2))

    assert resp.total == 1
    assert resp.results[0].snippet == "the snippet"
    assert resp.results[0].age == "2026-01-02"
    assert calls["query"] == "python async patterns"
    assert calls["count"] == 5


def test_search_per_call_fetch_content_false_overrides_instance(monkeypatch):
    def fake_rows(query, count=None, time_filter=None):
        return [{"url": "https://b.example", "title": "B", "snippet": "s", "age": "1d"}]

    monkeypatch.setattr(search_service, "searxng_search_results", fake_rows)
    svc = SearchService(fetch_content=True)
    resp = asyncio.run(svc.search("q", fetch_content=False))
    assert resp.results[0].age == "1d"
