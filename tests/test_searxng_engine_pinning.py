"""Regression tests for SearXNG engine pinning.

SearXNG unions an explicit ``engines`` parameter with ``categories``. The old
code sent both, so a "pinned" general search still queried every default engine
(google/duckduckgo/brave/startpage/...), which are CAPTCHA-blocked on datacenter
IPs. That filled the container logs with timeout/CAPTCHA noise and made every
search slower. These tests pin the "engines only" contract.
"""

import pytest

from services.search import providers


@pytest.fixture(autouse=True)
def _reset_breaker():
    providers._reset_searxng_circuit_breaker()
    yield
    providers._reset_searxng_circuit_breaker()


class _Response:
    def __init__(self, results):
        self._results = results

    def raise_for_status(self):
        return None

    def json(self):
        return {"results": self._results}


def _install_fake_get(monkeypatch, results):
    calls = []

    def fake_get(url, **kwargs):
        calls.append({"url": url, "params": kwargs["params"], "headers": kwargs["headers"]})
        return _Response(results)

    monkeypatch.setattr(providers, "_get_search_instance", lambda: "http://searx.test")
    monkeypatch.setattr(providers, "_get_search_settings", lambda: {})
    monkeypatch.setattr(providers.httpx, "get", fake_get)
    return calls


def test_general_search_pins_engines_without_categories(monkeypatch):
    calls = _install_fake_get(
        monkeypatch,
        [{"title": "Result", "url": "https://example.com", "content": "Snippet"}],
    )

    results = providers.searxng_search_api("zephyrus", count=1)

    assert results and results[0]["url"] == "https://example.com"
    assert calls[0]["params"]["engines"] == providers._GENERAL_ENGINES
    assert "categories" not in calls[0]["params"]
    # botdetection logs an ERROR when neither X-Forwarded-For nor X-Real-IP is set.
    assert calls[0]["headers"]["X-Real-IP"]


def test_news_search_pins_news_engines_without_categories(monkeypatch):
    calls = _install_fake_get(
        monkeypatch,
        [{"title": "Result", "url": "https://example.com", "content": "Snippet"}],
    )

    providers.searxng_search_api("latest AI news", count=1)

    assert calls[0]["params"]["engines"] == providers._NEWS_ENGINES
    assert "categories" not in calls[0]["params"]


def test_empty_pinned_search_retries_fallback_engines_not_defaults(monkeypatch):
    calls = _install_fake_get(monkeypatch, [])

    assert providers.searxng_search_api("zephyrus", count=1) == []

    # First attempt uses the primary pin; the last attempt uses the secondary
    # pin. Neither drops the pin to query the full default engine set.
    assert calls[0]["params"]["engines"] == providers._GENERAL_ENGINES
    assert calls[-1]["params"]["engines"] == providers._FALLBACK_ENGINES
    assert all("categories" not in call["params"] for call in calls)


def test_empty_engine_pin_falls_back_to_categories(monkeypatch):
    monkeypatch.setattr(providers, "_GENERAL_ENGINES", "")
    calls = _install_fake_get(
        monkeypatch,
        [{"title": "Result", "url": "https://example.com", "content": "Snippet"}],
    )

    providers.searxng_search_api("zephyrus", count=1)

    assert calls[0]["params"]["categories"] == "general"
    assert "engines" not in calls[0]["params"]
