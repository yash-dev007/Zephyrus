"""Search providers must not raise on a non-JSON response body (issue #1129).

`brave_search` already wraps `response.json()` in its own try/except that catches
`json.JSONDecodeError` and returns []. The Tavily, Serper, and Google PSE
providers parsed JSON inside the network try block, which only caught
`httpx.RequestError`/`RateLimitError` — so a provider returning a non-JSON body
(an HTML error page, a truncated/empty body, a gateway error) raised an
UNCAUGHT `json.JSONDecodeError` that aborted the search in the background. These
pin that all four providers degrade to [] on malformed JSON, matching brave.
"""

import json
import sys
import types

import httpx
import pytest

from services.search import providers
from services.search.analytics import RateLimitError


class _BadJSONResponse:
    """A 200 response whose body is not valid JSON (e.g. an HTML error page)."""
    status_code = 200

    def raise_for_status(self):
        return None

    def json(self):
        raise json.JSONDecodeError("Expecting value", "<html>down</html>", 0)


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    providers._reset_provider_breakers()
    providers._reset_searxng_circuit_breaker()
    # Keep everything offline + deterministic: no settings/DB, keys via env, and
    # both httpx verbs return a body that fails to decode.
    monkeypatch.setattr(providers, "_get_search_settings", lambda: {}, raising=False)
    monkeypatch.setattr(providers, "_safesearch_for", lambda *_a, **_k: None, raising=False)
    monkeypatch.setenv("DATA_BRAVE_API_KEY", "k")
    monkeypatch.setenv("TAVILY_API_KEY", "k")
    monkeypatch.setenv("SERPER_API_KEY", "k")
    monkeypatch.setenv("GOOGLE_API_KEY", "k")
    monkeypatch.setenv("GOOGLE_PSE_CX", "cx")
    monkeypatch.setattr(providers.httpx, "post", lambda *a, **k: _BadJSONResponse())
    monkeypatch.setattr(providers.httpx, "get", lambda *a, **k: _BadJSONResponse())


def test_tavily_malformed_json_returns_empty():
    assert providers.tavily_search("hello") == []


def test_serper_malformed_json_returns_empty():
    assert providers.serper_search("hello") == []


def test_google_pse_malformed_json_returns_empty():
    assert providers.google_pse_search("hello") == []


def test_brave_malformed_json_returns_empty():
    # Already correct on main — guards against regressing the reference behaviour.
    assert providers.brave_search("hello") == []


class _FakeResponse:
    def __init__(self, status_code=200, payload=None, raise_exc=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self._raise_exc = raise_exc

    def raise_for_status(self):
        if self._raise_exc is not None:
            raise self._raise_exc
        return None

    def json(self):
        return self._payload


def _http_status_error(status):
    request = httpx.Request("GET", "https://example.com/search")
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError("error", request=request, response=response)


def _install(monkeypatch, response):
    monkeypatch.setattr(providers.httpx, "get", lambda *a, **k: response)
    monkeypatch.setattr(providers.httpx, "post", lambda *a, **k: response)


@pytest.mark.parametrize("provider", ["brave", "google_pse", "tavily", "serper"])
def test_429_raises_rate_limit_error(monkeypatch, provider):
    _install(monkeypatch, _FakeResponse(status_code=429))
    with pytest.raises(RateLimitError):
        getattr(providers, f"{provider}_search")("hello")


@pytest.mark.parametrize("provider", ["brave", "google_pse", "tavily", "serper"])
def test_http_status_error_returns_empty(monkeypatch, provider):
    _install(monkeypatch, _FakeResponse(status_code=500, raise_exc=_http_status_error(500)))
    assert getattr(providers, f"{provider}_search")("hello") == []


def test_rows_always_have_age_key(monkeypatch):
    cases = [
        ("brave", {"web": {"results": [{"title": "T", "url": "https://e.com", "description": "S", "date": None}]}}),
        ("google_pse", {"items": [{"title": "T", "link": "https://e.com", "snippet": "S"}]}),
        ("tavily", {"results": [{"title": "T", "url": "https://e.com", "content": "S", "published_date": "2026-01-01"}]}),
        ("serper", {"organic": [{"title": "T", "link": "https://e.com", "snippet": "S", "date": None}]}),
    ]
    for name, payload in cases:
        _install(monkeypatch, _FakeResponse(payload=payload))
        rows = getattr(providers, f"{name}_search")("hello")
        assert len(rows) == 1, name
        assert "age" in rows[0], name
        assert rows[0]["age"] is not None, name


def test_searxng_rows_include_published_date_as_age(monkeypatch):
    providers._reset_searxng_circuit_breaker()
    monkeypatch.setattr(providers, "_get_search_instance", lambda: "http://searx.test")
    payload = {"results": [{"title": "T", "url": "https://e.com", "content": "S", "publishedDate": "2026-01-02"}]}
    _install(monkeypatch, _FakeResponse(payload=payload))
    rows = providers.searxng_search_api("hello", count=1)
    assert rows[0]["age"] == "2026-01-02"


def test_duckduckgo_lib_rows_include_age(monkeypatch):
    class _FakeDDGS:
        def text(self, query, **kwargs):
            return [{"title": "T", "href": "https://e.com", "body": "S", "age": "2 days ago"}]

    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=_FakeDDGS))
    rows = providers.duckduckgo_search("hello", count=1)
    assert rows[0]["age"] == "2 days ago"
