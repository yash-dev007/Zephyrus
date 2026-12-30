"""Offline provider-chain acceptance probes with controlled HTTP responses."""

import base64
import sys
import types

import httpx
import pytest

from services.search import core, providers
from services.search.analytics import RateLimitError


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    monkeypatch.setattr(providers, "_PROVIDER_BREAKERS", {})
    monkeypatch.setattr(providers, "_get_search_instance", lambda: "https://search.example")
    monkeypatch.setattr(providers, "_searxng_client_ip", lambda: "127.0.0.1")
    monkeypatch.setattr(providers, "_get_search_settings", lambda: {})
    monkeypatch.setattr(core, "_get_search_settings", lambda: {})
    monkeypatch.setattr(core, "_backoff_delay", lambda _: 0)


def responses(monkeypatch, status, **payload):
    calls = []

    def get(url, **kwargs):
        calls.append(kwargs["params"])
        return httpx.Response(status, request=httpx.Request("GET", url), json=payload)

    monkeypatch.setattr(providers.httpx, "get", get)
    return calls


def test_searxng_rate_limit_skips_same_host_retries(monkeypatch):
    calls = responses(monkeypatch, 429)
    with pytest.raises(RateLimitError):
        providers.searxng_search_api("topic")
    assert len(calls) == 1


def test_searxng_preserves_day_across_engine_fallbacks(monkeypatch):
    calls = responses(monkeypatch, 200, results=[])
    providers.searxng_search_api("today", time_filter="day")
    assert len(calls) > 1
    assert all(c.get("time_range") == "day" for c in calls)


def test_html_fallback_respects_day(monkeypatch):
    calls = responses(monkeypatch, 403)
    providers.searxng_search_api("today", time_filter="day")
    assert calls[-1].get("time_range") == "day"


def test_ddg_html_respects_day(monkeypatch):
    monkeypatch.setitem(sys.modules, "ddgs", None)
    calls = responses(monkeypatch, 200)
    providers.duckduckgo_search("today", time_filter="day")
    assert calls[0].get("df") == "d"


def test_ddgs_uses_backend_and_drops_relative_results(monkeypatch):
    calls = []

    class _FakeDDGS:
        def text(self, query, **kwargs):
            calls.append(kwargs)
            return [
                {"title": "Relative", "href": "/go/v1/abc", "body": "skip"},
                {"title": "Absolute", "href": "https://example.org", "body": "keep"},
            ]

    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=_FakeDDGS))
    rows = providers.duckduckgo_search("topic", count=2)
    assert [r["url"] for r in rows] == ["https://example.org"]
    # Default SafeSearch is strict; only a backend that honors safesearch is used.
    assert calls[0]["backend"] == "startpage"
    assert calls[0]["safesearch"] == "on"


def test_ddgs_safesearch_off_uses_yahoo_backend(monkeypatch):
    calls = []

    class _FakeDDGS:
        def text(self, query, **kwargs):
            calls.append(kwargs)
            return [{"title": "Example", "href": "https://example.org", "body": "S"}]

    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=_FakeDDGS))
    monkeypatch.setattr(providers, "_get_search_settings", lambda: {"search_safesearch": "off"})
    rows = providers.duckduckgo_search("topic", count=1)
    assert rows[0]["url"] == "https://example.org"
    assert calls[0]["backend"] == "yahoo"
    assert calls[0]["safesearch"] == "off"


def test_old_ddgs_without_backend_kwarg_empty_is_not_a_failure(monkeypatch):
    calls = []

    class _FakeDDGS:
        def text(self, query, **kwargs):
            if "backend" in kwargs:
                raise TypeError("unexpected keyword argument 'backend'")
            calls.append(kwargs)
            return []

    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=_FakeDDGS))
    monkeypatch.setattr(providers, "_bing_html_fallback", lambda *a, **k: [])
    rows = providers.duckduckgo_search("topic", count=1)
    assert rows == []
    assert not isinstance(rows, providers.ProviderFailure)
    assert len(calls) == 1
    assert providers._PROVIDER_BREAKERS.get("duckduckgo", {}).get("failures", 0) == 0


def test_ddgs_failure_uses_bing_html_fallback(monkeypatch):
    class _FakeDDGS:
        def text(self, query, **kwargs):
            raise RuntimeError("temporary failure")

    encoded = base64.urlsafe_b64encode(b"https://example.org").decode().rstrip("=")
    bing_html = f"""
    <html><body><ol>
      <li class="b_algo">
        <h2><a href="https://www.bing.com/ck/a?u=a1{encoded}&amp;ntb=1">Example</a></h2>
        <div class="b_caption"><p>Snippet</p></div>
      </li>
    </ol></body></html>
    """
    seen = {}

    class _Response:
        status_code = 200
        text = bing_html

        def raise_for_status(self):
            return None

    def fake_get(url, **kwargs):
        seen["url"] = url
        seen["params"] = kwargs.get("params", {})
        return _Response()

    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=_FakeDDGS))
    monkeypatch.setattr(providers.httpx, "get", fake_get)
    rows = providers.duckduckgo_search("topic", count=1)
    assert rows[0]["url"] == "https://example.org"
    assert seen["url"] == "https://www.bing.com/search"
    assert seen["params"]["mkt"] == "en-US"
    assert seen["params"]["adlt"] == "strict"


def test_bing_html_fallback_applies_year_filter(monkeypatch):
    seen = {}
    bing_html = """
    <html><body><ol>
      <li class="b_algo">
        <h2><a href="https://example.org">Example</a></h2>
        <p>Snippet</p>
      </li>
    </ol></body></html>
    """

    class _Response:
        status_code = 200
        text = bing_html

        def raise_for_status(self):
            return None

    def fake_get(url, **kwargs):
        seen["url"] = url
        seen["params"] = kwargs.get("params", {})
        return _Response()

    monkeypatch.setitem(sys.modules, "ddgs", None)
    monkeypatch.setattr(providers.httpx, "get", fake_get)
    rows = providers.duckduckgo_search("topic", count=1, time_filter="year")
    assert rows[0]["url"] == "https://example.org"
    assert seen["url"] == "https://www.bing.com/search"
    assert seen["params"]["adlt"] == "strict"
    assert seen["params"]["filters"].startswith('ex1:"ez5_')


def test_ddg_html_rate_limit_still_uses_bing_fallback(monkeypatch):
    monkeypatch.setitem(sys.modules, "ddgs", None)
    encoded = base64.urlsafe_b64encode(b"https://example.org").decode().rstrip("=")
    bing_html = f"""
    <ol><li class="b_algo">
      <h2><a href="https://www.bing.com/ck/a?u=a1{encoded}">Example</a></h2>
    </li></ol>
    """
    calls = []

    class _Response:
        def __init__(self, status_code, text):
            self.status_code = status_code
            self.text = text

        def raise_for_status(self):
            if self.status_code >= 400:
                req = httpx.Request("GET", "https://example.org")
                raise httpx.HTTPStatusError(
                    "error", request=req,
                    response=httpx.Response(self.status_code, request=req),
                )

    def fake_get(url, **kwargs):
        calls.append(url)
        if "duckduckgo" in url:
            return _Response(429, "")
        return _Response(200, bing_html)

    monkeypatch.setattr(providers.httpx, "get", fake_get)
    rows = providers.duckduckgo_search("topic", count=1)
    assert rows[0]["url"] == "https://example.org"
    assert len(calls) == 2


def test_ddg_html_failure_diagnosis_survives_empty_bing_fallback(monkeypatch):
    monkeypatch.setitem(sys.modules, "ddgs", None)

    def fake_get(url, **kwargs):
        if "duckduckgo" in url:
            return httpx.Response(503, request=httpx.Request("GET", url), text="")
        return httpx.Response(200, request=httpx.Request("GET", url), text="<html></html>")

    monkeypatch.setattr(providers.httpx, "get", fake_get)
    rows = providers.duckduckgo_search("topic", count=1)
    assert isinstance(rows, providers.ProviderFailure)
    assert rows.reason == "HTTP 503"


def test_ddg_challenge_is_actionable_and_not_retried(monkeypatch):
    monkeypatch.setitem(sys.modules, "ddgs", None)
    monkeypatch.setattr(core, "_get_search_settings", lambda: {"search_provider": "duckduckgo"})
    calls = responses(monkeypatch, 202, message="Please confirm this search was made by a human")
    rows, attempts = core._run_provider_chain("topic", 5)
    assert not rows
    assert attempts["duckduckgo"] == "error: human verification required"
    # One provider attempt: DuckDuckGo HTML (challenged) + Bing HTML fallback (empty).
    assert len(calls) == 2


def test_invalid_rows_do_not_suppress_fallback(monkeypatch):
    def provider(name, *args, **kwargs):
        if name == "searxng":
            return [None, {"url": "invalid"}, {"url": "javascript:void(0)"}]
        return [{"url": "https://example.org", "title": None, "snippet": None}]

    monkeypatch.setattr(core, "_call_provider", provider)
    rows, attempts = core._run_provider_chain("topic", 5)
    assert attempts["duckduckgo"] == "ok (1)"
    assert rows[0]["title"] and rows[0]["snippet"] == ""


def test_searxng_malformed_row_does_not_discard_next(monkeypatch):
    responses(monkeypatch, 200, results=[None, {"url": "https://example.org"}])
    rows = providers.searxng_search_api("topic", count=1)
    assert rows[0]["url"] == "https://example.org"

@pytest.mark.parametrize("case,diagnosis", [
    ("key", "missing API key"),
    ("breaker", "cooldown"),
    ("auth", "HTTP 401"),
    ("parse", "invalid response"),
    ("unknown", "unknown provider"),
])
def test_failure_diagnostics(monkeypatch, case, diagnosis):
    name = "unknown" if case == "unknown" else "serper"
    monkeypatch.setattr(core, "_get_search_settings", lambda: {"search_provider": name, "search_fallback_chain": "disabled"})
    monkeypatch.setattr(providers, "_get_provider_key", lambda _: "" if case == "key" else "secret")
    if case == "breaker":
        for _ in range(3):
            providers._record_provider_failure(name)
    attempts = []
    monkeypatch.setattr(core, "_record_provider_attempt_guarded", lambda *args: attempts.append(args))

    def post(*args, **kwargs):
        request = httpx.Request("POST", "https://example.org?key=secret")
        return httpx.Response(401 if case == "auth" else 200, request=request, text="bad")

    monkeypatch.setattr(providers.httpx, "post", post)
    rows, statuses = core._run_provider_chain("topic", 5)
    assert not rows
    assert statuses[name] == "error: " + diagnosis
    assert len(attempts) == (2 if case == "parse" else 1)
    assert attempts[0][1] == "error"


def test_unexpected_failure_redacted(monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("secret")

    monkeypatch.setattr(core, "_call_provider", fail)
    _, attempts = core._run_provider_chain("topic", 5)
    assert "secret" not in str(attempts)
    assert attempts["searxng"].startswith("error")


def test_slow_primary_leaves_time_for_fallback(monkeypatch):
    import threading
    import time

    release = threading.Event()

    def slow(name, *args, **kwargs):
        if name == "searxng":
            release.wait(2)
            return []
        return [{"url": "https://example.org"}]

    monkeypatch.setattr(core, "_call_provider", slow)
    try:
        rows, attempts = core._run_provider_chain("topic", 5, deadline=time.monotonic() + .4)
        assert rows
        assert attempts["searxng"] == "error: timeout"
    finally:
        release.set()


def test_site_operator_filters_before_limit(monkeypatch):
    calls = responses(monkeypatch, 200, results=[
        {"url": "https://notexample.org", "title": "Wrong suffix"},
        {"url": "https://example.org.fake.com/a", "title": "Wrong domain"},
        {"url": "https://docs.example.org/release", "title": "Release"},
    ])
    rows = providers.searxng_search_api("latest release site:example.org", count=1)
    assert [r["title"] for r in rows] == ["Release"]
    assert calls[0]["engines"] == providers._GENERAL_ENGINES


def test_site_mismatch_does_not_suppress_fallback(monkeypatch):
    def provider(name, *args, **kwargs):
        return [{"url": "https://bad.example" if name == "searxng" else "https://good.example"}]

    monkeypatch.setattr(core, "_call_provider", provider)
    rows, attempts = core._run_provider_chain("manual site:good.example", 5)
    assert rows[0]["url"] == "https://good.example"
    assert attempts["duckduckgo"] == "ok (1)"


def test_engine_interleaving_does_not_bury_relevant_result(monkeypatch):
    responses(monkeypatch, 200, results=[
        {"url": "https://example.org", "title": "Home"},
        {"url": "https://docs.example.org/guide", "title": "Compiler manual"},
    ])
    rows = providers.searxng_search_api("compiler manual", count=1)
    assert rows[0]["title"] == "Compiler manual"


def test_docs_prefer_specific_entry_and_merge_scheme_duplicates(monkeypatch):
    responses(monkeypatch, 200, results=[
        {"url": "http://docs.example.org", "title": "Example documentation"},
        {"url": "https://docs.example.org/#toc", "title": "Example documentation"},
        {"url": "https://docs.example.org/lib/paths.html", "title": "Paths"},
    ])
    rows = providers.searxng_search_api("Example paths documentation", count=1)
    assert rows[0]["title"] == "Paths"
    rows = providers.searxng_search_api("Example paths documentation", count=5)
    assert len(rows) == 2
    assert all(r["url"].startswith("https://") for r in rows)
