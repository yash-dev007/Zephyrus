"""Regression: client-aborted requests must not log a 500 ASGI traceback.

Starlette's ``BaseHTTPMiddleware`` raises ``RuntimeError("No response
returned.")`` when the downstream app finishes without sending a response
start — the normal outcome when a browser reloads/prefetches or an SSE client
reconnects. The outermost ``ClientDisconnectMiddleware`` converts that into a
quiet 499 and leaves genuine errors alone.
"""

import pytest

from core.middleware import ClientDisconnectMiddleware, is_client_disconnect_error


async def _drive(app, scope=None):
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = scope or {"type": "http", "method": "GET", "path": "/", "headers": []}
    await ClientDisconnectMiddleware(app)(scope, receive, send)
    return sent


async def test_disconnect_runtime_error_becomes_499():
    async def app(scope, receive, send):
        raise RuntimeError("No response returned.")

    sent = await _drive(app)

    assert sent[0]["type"] == "http.response.start"
    assert sent[0]["status"] == 499
    assert sent[-1]["type"] == "http.response.body"


async def test_genuine_errors_still_propagate():
    async def app(scope, receive, send):
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        await _drive(app)


async def test_no_second_response_when_headers_already_sent():
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        raise RuntimeError("No response returned.")

    sent = await _drive(app)

    assert [m["type"] for m in sent] == ["http.response.start"]
    assert sent[0]["status"] == 200


async def test_non_http_scope_passes_through():
    seen = {}

    async def app(scope, receive, send):
        seen["type"] = scope["type"]

    await ClientDisconnectMiddleware(app)({"type": "lifespan"}, None, None)

    assert seen["type"] == "lifespan"


def test_is_client_disconnect_error_classification():
    from starlette.requests import ClientDisconnect

    assert is_client_disconnect_error(RuntimeError("No response returned."))
    assert is_client_disconnect_error(ClientDisconnect())
    assert not is_client_disconnect_error(RuntimeError("something else"))
    assert not is_client_disconnect_error(ValueError("No response returned."))
