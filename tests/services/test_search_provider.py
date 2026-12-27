"""Offline provider-chain acceptance probes with controlled HTTP responses."""

import sys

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


def test_ddg_challenge_is_actionable_and_not_retried(monkeypatch):
    monkeypatch.setitem(sys.modules, "ddgs", None)
    monkeypatch.setattr(core, "_get_search_settings", lambda: {"search_provider": "duckduckgo"})
    calls = responses(monkeypatch, 202, message="Please confirm this search was made by a human")
    rows, attempts = core._run_provider_chain("topic", 5)
    assert not rows
    assert attempts["duckduckgo"] == "error: human verification required"
    assert len(calls) == 1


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
