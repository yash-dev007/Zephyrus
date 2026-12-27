"""Reliability: provider registry/dispatch, circuit breakers, backoff/deadline,
provider-attempt metrics, semantic rerank gating, and provider date quality.
"""
import inspect
import sys
import time
import types

import httpx
import pytest

from services.search import analytics as analytics_mod
from services.search import providers
from services.search.analytics import RateLimitError
from services.search import core as core_mod


# ── helpers ──────────────────────────────────────────────────────────────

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


@pytest.fixture(autouse=True)
def _reset_breakers():
    providers._reset_provider_breakers()
    providers._reset_searxng_circuit_breaker()
    yield
    providers._reset_provider_breakers()
    providers._reset_searxng_circuit_breaker()


@pytest.fixture
def provider_env(monkeypatch):
    monkeypatch.setattr(providers, "_get_search_settings", lambda: {}, raising=False)
    monkeypatch.setattr(providers, "_safesearch_for", lambda *_a, **_k: None, raising=False)
    monkeypatch.setenv("DATA_BRAVE_API_KEY", "k")
    monkeypatch.setenv("TAVILY_API_KEY", "k")
    monkeypatch.setenv("SERPER_API_KEY", "k")
    monkeypatch.setenv("GOOGLE_API_KEY", "k")
    monkeypatch.setenv("GOOGLE_PSE_CX", "cx")
    return monkeypatch


# ── 1. Registry ──────────────────────────────────────────────────────────

def test_registry_maps_all_providers():
    assert set(providers.PROVIDER_CALLABLES) == {
        "searxng", "brave", "duckduckgo", "google_pse", "tavily", "serper",
    }
    assert providers.get_provider_callable("brave") is providers.brave_search
    assert providers.get_provider_callable("searxng") is providers.searxng_search_api
    assert providers.get_provider_callable("nope") is None


def test_provider_signatures_accept_timeout():
    for name, fn in providers.PROVIDER_CALLABLES.items():
        params = inspect.signature(fn).parameters
        assert "timeout" in params, name
        assert "time_filter" in params, name


def test_call_provider_unknown_returns_empty():
    assert core_mod._call_provider("nope", "q", 5) == []


def test_call_provider_dispatches_via_registry_with_timeout(monkeypatch):
    seen = {}

    def fake(query, count=None, time_filter=None, timeout=None):
        seen.update(query=query, count=count, time_filter=time_filter, timeout=timeout)
        return [{"title": "T", "url": "https://e.com", "snippet": "s", "age": ""}]

    monkeypatch.setitem(providers.PROVIDER_CALLABLES, "brave", fake)
    core_mod._PROVIDER_TIMEOUT_SUPPORT.pop("brave", None)
    out = core_mod._call_provider("brave", "cats", 3, time_filter="day", timeout=7.5)
    assert out[0]["title"] == "T"
    assert seen == {"query": "cats", "count": 3, "time_filter": "day", "timeout": 7.5}


def test_call_provider_fixed_signature_fake_still_works(monkeypatch):
    # Fakes without a timeout param must not receive one (TypeError guard).
    def fake(query, count=None, time_filter=None):
        return [{"title": "T", "url": "https://e.com", "snippet": "s", "age": ""}]

    monkeypatch.setitem(providers.PROVIDER_CALLABLES, "tavily", fake)
    core_mod._PROVIDER_TIMEOUT_SUPPORT.pop("tavily", None)
    out = core_mod._call_provider("tavily", "q", 2, timeout=5)
    assert len(out) == 1


# ── 2. Circuit breakers ──────────────────────────────────────────────────

def test_breaker_trips_after_3_5xx_and_skips(monkeypatch, provider_env):
    calls = {"n": 0}

    def fake_post(*a, **k):
        calls["n"] += 1
        return _FakeResponse(status_code=500, raise_exc=_http_status_error(500))

    monkeypatch.setattr(providers.httpx, "post", fake_post)
    for _ in range(3):
        assert providers.tavily_search("hello") == []
    assert providers._PROVIDER_BREAKERS["tavily"]["failures"] >= 3
    assert providers._provider_is_down("tavily")
    # 4th call is short-circuited: no new HTTP call.
    assert providers.tavily_search("hello") == []
    assert calls["n"] == 3


def test_breaker_reset_clears_all(monkeypatch, provider_env):
    monkeypatch.setattr(
        providers.httpx, "post",
        lambda *a, **k: _FakeResponse(status_code=500, raise_exc=_http_status_error(503)),
    )
    for _ in range(3):
        providers.serper_search("hello")
    assert providers._provider_is_down("serper")
    providers._reset_searxng_circuit_breaker()
    assert not providers._provider_is_down("serper")
    assert providers._PROVIDER_BREAKERS.get("serper") is None


def test_breaker_success_resets_failure_count(monkeypatch, provider_env):
    state = {"fail": True}

    def fake_get(*a, **k):
        if state["fail"]:
            return _FakeResponse(status_code=500, raise_exc=_http_status_error(500))
        return _FakeResponse(payload={"web": {"results": [
            {"title": "T", "url": "https://e.com", "description": "s"},
        ]}})

    monkeypatch.setattr(providers.httpx, "get", fake_get)
    providers.brave_search("q")
    providers.brave_search("q")
    assert providers._PROVIDER_BREAKERS["brave"]["failures"] == 2
    state["fail"] = False
    assert providers.brave_search("q")
    assert providers._PROVIDER_BREAKERS["brave"]["failures"] == 0
    state["fail"] = True
    providers.brave_search("q")
    providers.brave_search("q")
    assert not providers._provider_is_down("brave")


def test_breaker_429_does_not_count(monkeypatch, provider_env):
    calls = {"n": 0}

    def fake_post(*a, **k):
        calls["n"] += 1
        return _FakeResponse(status_code=429)

    monkeypatch.setattr(providers.httpx, "post", fake_post)
    for _ in range(4):
        with pytest.raises(RateLimitError):
            providers.tavily_search("hello")
    assert calls["n"] == 4  # never short-circuited
    assert not providers._provider_is_down("tavily")


def test_breaker_request_error_counts(monkeypatch, provider_env):
    def boom(*a, **k):
        raise httpx.ConnectError("refused", request=httpx.Request("POST", "https://x"))

    monkeypatch.setattr(providers.httpx, "post", boom)
    for _ in range(3):
        assert providers.serper_search("q") == []
    assert providers._provider_is_down("serper")


# ── 3. Quality dates ─────────────────────────────────────────────────────

def test_google_pse_pagemap_published_time(monkeypatch, provider_env):
    payload = {"items": [{
        "title": "T", "link": "https://e.com", "snippet": "S",
        "pagemap": {"metatags": [{"article:published_time": "2026-03-04T05:06:07Z"}]},
    }]}
    monkeypatch.setattr(providers.httpx, "get", lambda *a, **k: _FakeResponse(payload=payload))
    rows = providers.google_pse_search("hello")
    assert rows[0]["age"] == "2026-03-04T05:06:07Z"


def test_google_pse_malformed_pagemap_age_empty(monkeypatch, provider_env):
    payload = {"items": [
        {"title": "T", "link": "https://e.com", "snippet": "S", "pagemap": "oops"},
        {"title": "T2", "link": "https://e2.com", "snippet": "S", "pagemap": {"metatags": []}},
        {"title": "T3", "link": "https://e3.com", "snippet": "S"},
    ]}
    monkeypatch.setattr(providers.httpx, "get", lambda *a, **k: _FakeResponse(payload=payload))
    rows = providers.google_pse_search("hello")
    assert [r["age"] for r in rows] == ["", "", ""]


def test_duckduckgo_lib_date_field(monkeypatch):
    class _FakeDDGS:
        def text(self, query, **kwargs):
            return [{"title": "T", "href": "https://e.com", "body": "S", "date": "2026-01-09", "age": "3 days ago"}]

    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=_FakeDDGS))
    rows = providers.duckduckgo_search("hello", count=1)
    assert rows[0]["age"] == "2026-01-09"


# ── 4/5. Core chain: backoff, deadline, timeout, metrics ─────────────────

@pytest.fixture
def core(monkeypatch):
    mod = core_mod
    monkeypatch.setattr(mod, "_get_search_settings", lambda: {"search_provider": "searxng"})
    # Avoid real sleeps in retry tests unless a test patches its own recorder.
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    return mod


def test_backoff_delay_values():
    assert core_mod._backoff_delay(0) == 0.2
    assert core_mod._backoff_delay(1) == 0.4
    assert core_mod._backoff_delay(2) == 0.8
    assert core_mod._backoff_delay(10) == 1.0


def test_backoff_sleeps_before_second_attempt_on_empty(core, monkeypatch):
    sleeps = []
    monkeypatch.setattr(core.time, "sleep", lambda s: sleeps.append(s))
    calls = {"n": 0}

    def fake(name, query, count, time_filter=None, timeout=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return []
        return [{"title": "T", "url": "https://e.com", "snippet": "s", "age": ""}]

    monkeypatch.setattr(core, "_call_provider", fake)
    results, attempts = core._run_provider_chain("q", 5)
    assert results
    assert attempts["searxng"].startswith("ok")
    assert sleeps == [0.2]


def test_backoff_sleeps_before_second_attempt_on_error(core, monkeypatch):
    sleeps = []
    monkeypatch.setattr(core.time, "sleep", lambda s: sleeps.append(s))
    calls = {"n": 0}

    def fake(name, query, count, time_filter=None, timeout=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ValueError("boom")
        return [{"title": "T", "url": "https://e.com", "snippet": "s", "age": ""}]

    monkeypatch.setattr(core, "_call_provider", fake)
    results, _ = core._run_provider_chain("q", 5)
    assert results
    assert sleeps == [0.2]


def test_rate_limited_no_sleep_no_retry(core, monkeypatch):
    sleeps = []
    monkeypatch.setattr(core.time, "sleep", lambda s: sleeps.append(s))
    calls = []

    def fake(name, query, count, time_filter=None, timeout=None):
        calls.append(name)
        if name == "searxng":
            raise RateLimitError("429")
        return [{"title": "T", "url": "https://e.com", "snippet": "s", "age": ""}]

    monkeypatch.setattr(core, "_call_provider", fake)
    results, attempts = core._run_provider_chain("q", 5)
    assert calls == ["searxng", "duckduckgo"]
    assert attempts["searxng"] == "rate_limited"
    assert sleeps == []


def test_timeout_forwarded_to_call_provider(core, monkeypatch):
    seen = {}

    def fake(name, query, count, time_filter=None, timeout=None):
        seen["timeout"] = timeout
        return [{"title": "T", "url": "https://e.com", "snippet": "s", "age": ""}]

    monkeypatch.setattr(core, "_call_provider", fake)
    deadline = time.monotonic() + 10
    results, _ = core._run_provider_chain("q", 5, deadline=deadline)
    assert results
    assert seen["timeout"] is not None
    assert 0 < seen["timeout"] <= 10


def test_timeout_not_forwarded_to_fixed_signature_fake(core, monkeypatch):
    def fake(name, query, count, time_filter=None):
        return [{"title": "T", "url": "https://e.com", "snippet": "s", "age": ""}]

    monkeypatch.setattr(core, "_call_provider", fake)
    results, _ = core._run_provider_chain("q", 5, deadline=time.monotonic() + 10)
    assert results


def test_deadline_stops_chain_no_call_no_sleep(core, monkeypatch):
    sleeps = []
    monkeypatch.setattr(core.time, "sleep", lambda s: sleeps.append(s))

    def fail(*a, **k):
        raise AssertionError("must not be called past deadline")

    monkeypatch.setattr(core, "_call_provider", fail)
    results, attempts = core._run_provider_chain("q", 5, deadline=time.monotonic() - 1)
    assert results == [] and attempts == {}
    assert sleeps == []


def test_record_provider_attempt_called(core, monkeypatch):
    recorded = []
    monkeypatch.setattr(
        analytics_mod, "record_provider_attempt",
        lambda provider, outcome, latency_s: recorded.append((provider, outcome, latency_s)),
        raising=False,
    )

    def fake(name, query, count, time_filter=None, timeout=None):
        return [{"title": "T", "url": "https://e.com", "snippet": "s", "age": ""}]

    monkeypatch.setattr(core, "_call_provider", fake)
    core._run_provider_chain("q", 5)
    assert recorded and recorded[0][0] == "searxng"
    assert recorded[0][1] == "success"
    assert isinstance(recorded[0][2], float) and recorded[0][2] >= 0


def test_record_provider_attempt_outcomes(core, monkeypatch):
    recorded = []
    monkeypatch.setattr(
        analytics_mod, "record_provider_attempt",
        lambda provider, outcome, latency_s: recorded.append((provider, outcome)),
        raising=False,
    )
    calls = {"n": 0}

    def fake(name, query, count, time_filter=None, timeout=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return []  # empty, then retry succeeds
        return [{"title": "T", "url": "https://e.com", "snippet": "s", "age": ""}]

    monkeypatch.setattr(core, "_call_provider", fake)
    core._run_provider_chain("q", 5)
    assert recorded == [("searxng", "empty"), ("searxng", "success")]


def test_record_provider_attempt_error_and_rate_limited(core, monkeypatch):
    recorded = []
    monkeypatch.setattr(
        analytics_mod, "record_provider_attempt",
        lambda provider, outcome, latency_s: recorded.append((provider, outcome)),
        raising=False,
    )

    def fake(name, query, count, time_filter=None, timeout=None):
        if name == "searxng":
            raise RateLimitError("429")
        return [{"title": "T", "url": "https://e.com", "snippet": "s", "age": ""}]

    monkeypatch.setattr(core, "_call_provider", fake)
    core._run_provider_chain("q", 5)
    assert ("searxng", "rate_limited") in recorded
    assert ("duckduckgo", "success") in recorded


def test_metrics_failure_never_breaks_search(core, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("metrics down")

    monkeypatch.setattr(analytics_mod, "record_provider_attempt", boom, raising=False)

    def fake(name, query, count, time_filter=None, timeout=None):
        return [{"title": "T", "url": "https://e.com", "snippet": "s", "age": ""}]

    monkeypatch.setattr(core, "_call_provider", fake)
    results, _ = core._run_provider_chain("q", 5)
    assert results


# ── 7. Semantic rerank ───────────────────────────────────────────────────

ROWS = [
    {"title": "A", "url": "https://a.example", "snippet": "alpha", "age": ""},
    {"title": "B", "url": "https://b.example", "snippet": "beta", "age": ""},
]


class _FakeEmbedClient:
    def encode(self, texts):
        return [[float(len(t)), 0.0] for t in texts]


def test_semantic_rerank_disabled_by_default(core, monkeypatch):
    called = {"n": 0}

    def fake_client():
        called["n"] += 1
        return _FakeEmbedClient()

    import src.embeddings as emb
    monkeypatch.setattr(emb, "get_embedding_client", fake_client)
    out = core._maybe_semantic_rerank("q", list(ROWS))
    assert out == ROWS
    assert called["n"] == 0


def test_semantic_rerank_enabled_with_fake_embedder(core, monkeypatch):
    monkeypatch.setattr(
        core, "_get_search_settings",
        lambda: {"search_provider": "searxng", "search_semantic_rerank": True},
    )
    import src.embeddings as emb
    monkeypatch.setattr(emb, "get_embedding_client", lambda: _FakeEmbedClient())

    seen = {}

    def fake_rerank(query, results, embed_fn):
        seen["vectors"] = embed_fn(["hello", "world"])
        return list(reversed(results))

    import services.search.ranking as ranking_mod
    monkeypatch.setattr(ranking_mod, "semantic_rerank", fake_rerank, raising=False)
    out = core._maybe_semantic_rerank("q", list(ROWS))
    assert [r["title"] for r in out] == ["B", "A"]
    assert seen["vectors"] == [[5.0, 0.0], [5.0, 0.0]]


def test_semantic_rerank_no_client_returns_original(core, monkeypatch):
    monkeypatch.setattr(
        core, "_get_search_settings",
        lambda: {"search_semantic_rerank": True},
    )
    import src.embeddings as emb
    monkeypatch.setattr(emb, "get_embedding_client", lambda: None)
    assert core._maybe_semantic_rerank("q", list(ROWS)) == ROWS


def test_semantic_rerank_exception_returns_original(core, monkeypatch):
    monkeypatch.setattr(
        core, "_get_search_settings",
        lambda: {"search_semantic_rerank": True},
    )
    import src.embeddings as emb
    monkeypatch.setattr(emb, "get_embedding_client", lambda: _FakeEmbedClient())
    import services.search.ranking as ranking_mod

    def boom(*a, **k):
        raise RuntimeError("rerank down")

    monkeypatch.setattr(ranking_mod, "semantic_rerank", boom, raising=False)
    assert core._maybe_semantic_rerank("q", list(ROWS)) == ROWS
