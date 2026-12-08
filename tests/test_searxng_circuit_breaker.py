"""Regression tests for dead-provider handling in web search.

A SearXNG instance that is not running used to cost ~9s per attempt (JSON
request + HTML fallback against the same dead host) and comprehensive search
retried it twice. That pushed otherwise-successful DuckDuckGo fallback searches
past the agent's tool timeout, which then reported "web_search timed out" and
threw the valid results away. These tests pin the fail-fast behaviour.
"""

import pytest

from services.search import providers
from src.agent_tools import web_tools


@pytest.fixture(autouse=True)
def _reset_searxng_breaker():
    providers._reset_searxng_circuit_breaker()
    yield
    providers._reset_searxng_circuit_breaker()


def test_searxng_connection_failure_skips_html_fallback_and_trips_breaker(monkeypatch):
    calls = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs.get("params")))
        raise providers.httpx.ConnectError("connection refused")

    monkeypatch.setattr(providers, "_get_search_instance", lambda: "http://searx.test")
    monkeypatch.setattr(providers.httpx, "get", fake_get)

    assert providers.searxng_search_api("zephyrus", count=1) == []
    # Only the JSON request ran; the HTML fallback targets the same dead host.
    assert len(calls) == 1
    assert providers._searxng_is_down("http://searx.test")

    # While the breaker is open the next search must not touch the network.
    assert providers.searxng_search_api("zephyrus", count=1) == []
    assert len(calls) == 1

    monkeypatch.setattr(providers, "_get_search_instance", lambda: "http://replacement.test")
    providers.searxng_search_api("zephyrus", count=1)
    assert calls[-1][0] == "http://replacement.test/search"


@pytest.mark.parametrize("error", [ValueError("bad payload"), providers.httpx.ReadTimeout("slow query")])
def test_searxng_non_connection_error_still_uses_html_fallback(monkeypatch, error):
    calls = []

    class _Response:
        is_success = True
        text = (
            '<article class="result">'
            '<h3><a href="https://example.com">Example</a></h3>'
            '<p class="content">Snippet</p>'
            "</article>"
        )

    def fake_get(url, **kwargs):
        calls.append(url)
        params = kwargs.get("params") or {}
        if params.get("format") == "json":
            raise error
        return _Response()

    monkeypatch.setattr(providers, "_get_search_instance", lambda: "http://searx.test")
    monkeypatch.setattr(providers.httpx, "get", fake_get)

    results = providers.searxng_search_api("zephyrus", count=1)

    assert results and results[0]["url"] == "https://example.com"
    assert len(calls) == 2
    assert not providers._searxng_is_down("http://searx.test")


def test_web_search_timeout_is_configurable(monkeypatch):
    monkeypatch.delenv("WEB_SEARCH_TIMEOUT_SECONDS", raising=False)
    assert web_tools._web_search_timeout_seconds() == 60.0

    monkeypatch.setenv("WEB_SEARCH_TIMEOUT_SECONDS", "90")
    assert web_tools._web_search_timeout_seconds() == 90.0

    monkeypatch.setenv("WEB_SEARCH_TIMEOUT_SECONDS", "not-a-number")
    assert web_tools._web_search_timeout_seconds() == 60.0

    monkeypatch.setenv("WEB_SEARCH_TIMEOUT_SECONDS", "0.1")
    assert web_tools._web_search_timeout_seconds() == 5.0
