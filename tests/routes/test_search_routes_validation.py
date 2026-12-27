"""Status-code contract for routes/search_routes.py.

Body keys are unchanged for frontend compatibility; only status codes and
the async (to_thread) execution changed.
"""
from fastapi import FastAPI
from fastapi.testclient import TestClient

import routes.search_routes as routes_mod


def _client(monkeypatch, comprehensive=None, call_provider=None):
    if comprehensive is not None:
        monkeypatch.setattr(routes_mod, "comprehensive_web_search", comprehensive)
    if call_provider is not None:
        monkeypatch.setattr(routes_mod, "_call_provider", call_provider)
    app = FastAPI()
    app.include_router(routes_mod.setup_search_routes(None))
    return TestClient(app, raise_server_exceptions=False)


def test_search_missing_query_422(monkeypatch):
    client = _client(monkeypatch, comprehensive=lambda *a, **k: ("x", []))
    res = client.post("/api/search", json={})
    assert res.status_code == 422
    assert res.json() == {"context": "", "sources": [], "error": "query is required"}


def test_search_invalid_time_filter_422(monkeypatch):
    client = _client(monkeypatch, comprehensive=lambda *a, **k: ("x", []))
    res = client.post("/api/search", json={"query": "q", "time_filter": "decade"})
    assert res.status_code == 422
    body = res.json()
    assert body["context"] == "" and body["sources"] == []
    assert "error" in body


def test_search_success_200_and_time_filter_forwarded(monkeypatch):
    calls = {}

    def fake(query, return_sources=False, time_filter=None):
        calls["time_filter"] = time_filter
        return ("ctx", [{"url": "https://a.example", "title": "A"}])

    client = _client(monkeypatch, comprehensive=fake)
    res = client.post("/api/search", json={"query": "q", "time_filter": "week"})
    assert res.status_code == 200
    assert res.json() == {
        "context": "ctx",
        "sources": [{"url": "https://a.example", "title": "A"}],
    }
    assert calls["time_filter"] == "week"


def test_search_exception_502(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("upstream down")

    client = _client(monkeypatch, comprehensive=boom)
    res = client.post("/api/search", json={"query": "q"})
    assert res.status_code == 502
    body = res.json()
    assert body["context"] == "" and body["sources"] == []
    assert body["error"] == "upstream down"


def test_query_provider_failure_is_distinct_from_no_matches(monkeypatch):
    from services.search.providers import ProviderFailure

    responses = iter([ProviderFailure("cooldown"), []])
    client = _client(monkeypatch, call_provider=lambda *a: next(responses))
    payload = {"provider": "brave", "query": "q"}
    failed = client.post("/api/search/query", json=payload)
    assert failed.status_code == 502
    assert failed.json()["error"] == "cooldown"
    empty = client.post("/api/search/query", json=payload)
    assert empty.status_code == 200
    assert empty.json()["results"] == [] and "error" not in empty.json()


def test_query_missing_query_422(monkeypatch):
    client = _client(monkeypatch, call_provider=lambda *a: [])
    res = client.post("/api/search/query", json={"provider": "brave"})
    assert res.status_code == 422
    assert res.json() == {
        "results": [], "provider": "brave", "error": "query is required",
    }


def test_query_unknown_provider_400(monkeypatch):
    client = _client(monkeypatch, call_provider=lambda *a: [])
    res = client.post(
        "/api/search/query", json={"query": "q", "provider": "nope"},
    )
    assert res.status_code == 400
    assert res.json() == {
        "results": [], "provider": "nope", "error": "Unknown provider",
    }


def test_query_invalid_time_filter_422(monkeypatch):
    client = _client(monkeypatch, call_provider=lambda *a: [])
    res = client.post("/api/search/query", json={
        "query": "q", "provider": "brave", "time_filter": "decade",
    })
    assert res.status_code == 422
    assert res.json()["results"] == []
    assert res.json()["provider"] == "brave"
    assert "error" in res.json()


def test_query_provider_exception_502(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("429-ish failure")

    client = _client(monkeypatch, call_provider=boom)
    res = client.post(
        "/api/search/query", json={"query": "q", "provider": "brave"},
    )
    assert res.status_code == 502
    body = res.json()
    assert body["results"] == [] and body["provider"] == "brave"
    assert body["error"] == "429-ish failure"
    assert "time" in body


def test_query_count_clamped(monkeypatch):
    seen = {}

    def fake(provider, query, count, time_filter=None):
        seen["count"] = count
        return [{"url": "https://a.example", "title": "A"}]

    client = _client(monkeypatch, call_provider=fake)
    res = client.post("/api/search/query", json={
        "query": "q", "provider": "brave", "count": 999,
    })
    assert res.status_code == 200
    assert seen["count"] == 20

    res = client.post("/api/search/query", json={
        "query": "q", "provider": "brave", "count": -5,
    })
    assert res.status_code == 200
    assert seen["count"] == 10  # non-positive guarded to the default


def test_query_success_shape_unchanged(monkeypatch):
    client = _client(
        monkeypatch,
        call_provider=lambda *a, **k: [{"url": "https://a.example", "title": "A"}],
    )
    res = client.post(
        "/api/search/query", json={"query": "q", "provider": "brave"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["results"] == [{"url": "https://a.example", "title": "A"}]
    assert body["provider"] == "brave"
    assert "time" in body and "error" not in body
