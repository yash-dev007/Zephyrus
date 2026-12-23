"""Shared request authorization and response middleware."""

import os
import secrets

from fastapi import HTTPException, Request
from starlette.datastructures import Headers
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import Response

try:  # anyio ships with Starlette; the guard is best-effort if it ever doesn't.
    from anyio import EndOfStream as _EndOfStream
except Exception:  # pragma: no cover
    _EndOfStream = ()  # type: ignore[assignment]

try:  # Raised by Request.body()/stream() when the peer goes away.
    from starlette.requests import ClientDisconnect as _StarletteClientDisconnect
except Exception:  # pragma: no cover
    _StarletteClientDisconnect = ()  # type: ignore[assignment]

try:  # Raised by uvicorn's send() on a closed socket.
    from uvicorn.protocols.utils import ClientDisconnected as _UvicornClientDisconnected
except Exception:  # pragma: no cover
    _UvicornClientDisconnected = ()  # type: ignore[assignment]

_CLIENT_DISCONNECT_ERRORS = tuple(
    t
    for t in (_EndOfStream, _StarletteClientDisconnect, _UvicornClientDisconnected)
    if isinstance(t, type)
)


# Per-process token that lets the in-app tool layer hit admin-gated
# routes via HTTP loopback (the agent's tool calls don't carry the
# admin user's session cookie). Set once at import; tools read the
# same value from this module. Never persisted or exposed externally.
INTERNAL_TOOL_TOKEN = os.environ.get("ZEPHYRUS_INTERNAL_TOKEN") or secrets.token_hex(32)
INTERNAL_TOOL_HEADER = "X-Zephyrus-Internal-Token"
# Pseudo-username on in-process tool-loopback requests; require_admin trusts it and it is reserved.
INTERNAL_TOOL_USER = "internal-tool"


def is_cors_preflight(method: str, headers) -> bool:
    """True for a genuine CORS preflight: an OPTIONS request carrying the
    Access-Control-Request-Method header. Such requests are credential-less by
    design and must reach CORSMiddleware to be answered -- gating them on auth
    401s the preflight and breaks every cross-origin browser/WebView client.
    Pure so it can be unit-tested without standing up the app."""
    return method == "OPTIONS" and "access-control-request-method" in headers


# Wire prefix for issued API tokens (``API_TOKEN_PREFIX`` + urlsafe secret).
# The auth middleware only accepts bearer tokens carrying it; tokens issued
# under a previous prefix are retired and must not authenticate.
API_TOKEN_PREFIX = "zep_"
API_BEARER_PREFIX = "Bearer " + API_TOKEN_PREFIX


def is_api_bearer_header(auth_header: str | None) -> bool:
    """True when Authorization carries a current-prefix API bearer token.
    Pure so it can be unit-tested without standing up the app (mirrors
    is_cors_preflight). Any other scheme or prefix falls through to cookie
    auth in the middleware and fails closed."""
    return bool(auth_header) and auth_header.startswith(API_BEARER_PREFIX)


def is_client_disconnect_error(exc: BaseException) -> bool:
    """True for the errors Starlette raises when a client aborts mid-request.

    ``BaseHTTPMiddleware.call_next`` raises ``RuntimeError("No response
    returned.")`` when the downstream app finishes without sending a response
    start — the normal outcome when the browser closes/reloads the connection
    before the handler replies. ``anyio.EndOfStream`` is the lower-level
    variant. Neither is an application bug, so they must not surface as 500s.
    """
    if isinstance(exc, RuntimeError) and "No response returned" in str(exc):
        return True
    return isinstance(exc, _CLIENT_DISCONNECT_ERRORS)


class ClientDisconnectMiddleware:
    """Turn client-aborted requests into a quiet 499 instead of a 500 traceback.

    Starlette's ``BaseHTTPMiddleware`` (used by the auth/timeout/activity
    layers) re-raises ``RuntimeError("No response returned.")`` when the
    client disconnects before a response starts. That exception propagates to
    ``ServerErrorMiddleware``/uvicorn, which logs a full ASGI traceback for
    every aborted request (page reload, prefetch, SSE reconnect). This
    outermost guard catches only that specific condition, completes the ASGI
    cycle with 499 ("client closed request"), and re-raises everything else so
    genuine handler errors still surface.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response_started = False

        async def send_wrapper(message):
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:
            if not is_client_disconnect_error(exc):
                raise
            if response_started:
                # Headers already went out; there is nothing left to send.
                return
            try:
                await send({
                    "type": "http.response.start",
                    "status": 499,
                    "headers": [(b"content-length", b"0")],
                })
                await send({"type": "http.response.body", "body": b""})
            except Exception:
                # The socket is gone — swallow the secondary send failure.
                pass


# Headers that prove a request was forwarded by a proxy/tunnel (cloudflared,
# nginx, Caddy, Tailscale Funnel, …). cloudflared connects to the app FROM
# 127.0.0.1, so without this check every tunneled request would look like
# loopback and could bypass auth.
_PROXY_FWD_HEADERS = (
    "cf-connecting-ip", "cf-ray", "cf-visitor",
    "x-forwarded-for", "x-forwarded-host", "x-real-ip", "forwarded",
)

def is_trusted_loopback(request: Request) -> bool:
    """True ONLY for a DIRECT loopback connection with no proxy/tunnel
    forwarding headers. A bare ``client.host in ('127.0.0.1','::1')`` check is
    unsafe behind a Cloudflare tunnel / reverse proxy: those connect from
    loopback, so a remote visitor would otherwise inherit local trust and
    slip past LOCALHOST_BYPASS or spoof the internal-tool path. Zephyrus's own
    in-process agent loopback calls carry none of these headers, so they still
    qualify."""
    host = request.client.host if request.client else None
    if host not in ("127.0.0.1", "::1"):
        return False
    for _h in _PROXY_FWD_HEADERS:
        if request.headers.get(_h):
            return False
    return True


def require_admin(request: Request):
    """Raise 403 if the current user isn't an admin.
    Allows access when auth is explicitly disabled, or when the request carries
    the in-process internal-tool token used by loopback agent tools.
    """
    # In-process bypass for tool-layer loopback calls. Two paths:
    # (a) header-direct (caller set X-Zephyrus-Internal-Token), or
    # (b) the auth middleware already validated the token and stamped
    #     request.state.current_user = "internal-tool".
    token = request.headers.get(INTERNAL_TOOL_HEADER)
    if token and secrets.compare_digest(token.encode("utf-8"), INTERNAL_TOOL_TOKEN.encode("utf-8")):
        return
    user = getattr(request.state, "current_user", None)
    if user == INTERNAL_TOOL_USER:
        return

    auth_mgr = getattr(request.app.state, "auth_manager", None)
    if os.getenv("AUTH_ENABLED", "true").lower() == "false":
        return
    if not auth_mgr or not auth_mgr.is_configured:
        raise HTTPException(403, "Admin only")
    if not user or not auth_mgr.is_admin(user):
        raise HTTPException(403, "Admin only")


class SSESafeGZipMiddleware(GZipMiddleware):
    """Stream SSE directly and delegate other HTTP responses to Starlette."""

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or "gzip" not in Headers(scope=scope).get("accept-encoding", ""):
            await self.app(scope, receive, send)
            return

        async def route_response(scope, receive, compressed_send):
            downstream = compressed_send

            async def send_message(message):
                nonlocal downstream
                if message["type"] == "http.response.start":
                    headers = Headers(raw=message.get("headers", []))
                    media_type = headers.get("content-type", "").partition(";")[0].strip().lower()
                    if media_type == "text/event-stream":
                        downstream = send
                await downstream(message)

            await self.app(scope, receive, send_message)

        # Each request owns its response decision. Use the public middleware
        # interface so SSE handling is independent of Starlette's gzip internals.
        gzip = GZipMiddleware(route_response, minimum_size=self.minimum_size, compresslevel=self.compresslevel)
        await gzip(scope, receive, send)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Add standard security headers to all responses."""

    async def dispatch(self, request: Request, call_next) -> Response:
        # Generate a per-request nonce for inline scripts
        nonce = secrets.token_hex(16)
        request.state.csp_nonce = nonce

        response = await call_next(request)
        path = request.url.path

        # Tool render endpoints
        is_tool_render = path.startswith("/api/tools/") and path.endswith("/render")
        # Document library PDF preview endpoint
        is_document_pdf_preview = path.startswith("/api/document/") and path.endswith("/render-pdf")
        # Visual report pages are self-contained HTML — need inline scripts + external images
        is_report = path.startswith("/api/research/report/")

        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"

        is_https = (
            request.url.scheme == "https"
            or request.headers.get("X-Forwarded-Proto") == "https"
        )
        if is_https:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"

        if is_report:
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; "
                "script-src 'self' 'unsafe-inline'; "
                "style-src 'self' 'unsafe-inline'; "
                "font-src 'self'; "
                "img-src 'self' data: blob: https:; "
                "connect-src 'self'; "
                "frame-ancestors 'none'"
            )
        elif is_tool_render:
            # Skip framing headers for tools.
            pass
        elif is_document_pdf_preview:
            response.headers["X-Frame-Options"] = "SAMEORIGIN"
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; "
                "frame-ancestors 'self'"
            )
        else:
            response.headers["X-Frame-Options"] = "DENY"
            # NOTE: `style-src 'unsafe-inline'` is intentionally retained.
            # `static/index.html` and `static/login.html` ship inline <style>
            # blocks, and several JS modules build runtime `style=""` attrs.
            # Migrating to nonce-only requires templating the HTML files +
            # auditing every JS-set style attribute. Since inline styles
            # don't execute script, the residual risk is visual-only.
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; "
                f"script-src 'self' 'nonce-{nonce}' https://cdn.jsdelivr.net; "
                "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                "font-src 'self' https://cdn.jsdelivr.net; "
                "img-src 'self' data: blob: https:; "
                "media-src 'self' blob:; "
                "connect-src 'self'; "
                "frame-src 'self'; "
                "frame-ancestors 'none'"
            )
        return response
