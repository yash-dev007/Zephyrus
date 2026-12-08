"""Endpoint and model capability detection for the agent loop."""
from __future__ import annotations

from typing import List, Optional
from urllib.parse import urlparse
_API_HOSTS = frozenset([
    "api.openai.com", "api.anthropic.com",
    "openrouter.ai", "api.groq.com",
    "api.mistral.ai", "api.cohere.com",
    "api.deepseek.com", "deepseek.com",
    "api.together.xyz", "api.fireworks.ai",
    "api.perplexity.ai", "api.x.ai",
    "ollama.com", "api.venice.ai", "api.kimi.com",
    "api.githubcopilot.com",
])
_MCP_KEYWORDS = frozenset(["mcp", "browse", "browser", "website", "calendar", "event", "email",
                           "gmail", "screenshot", "navigate", "click", "miniflux", "rss", "feed"])
def _host_in_api_hosts(endpoint_url: str) -> bool:
    """True when the endpoint host is (or is a subdomain of) a known API host.

    Substring matching on the full URL let ``api.openai.com.evil.example``
    through; match the parsed hostname instead.
    """
    try:
        host = (urlparse(endpoint_url or "").hostname or "").lower()
    except Exception:
        return False
    if not host:
        return False
    return any(host == h or host.endswith("." + h) for h in _API_HOSTS)


def _is_ollama_openai_compat_url(endpoint_url: str) -> bool:
    """Return True for local Ollama's OpenAI-compatible /v1 surface.

    Ollama's /v1 endpoint accepts the OpenAI chat shape, but model-level tool
    streaming is uneven. Some local models terminate after a token when schemas
    are present. Keep native schemas opt-in via ModelEndpoint.supports_tools.
    """
    try:
        parsed = urlparse(endpoint_url or "")
    except Exception:
        return False
    path = (parsed.path or "").rstrip("/")
    return parsed.port == 11434 and (path == "/v1" or path.startswith("/v1/"))


def _endpoint_lookup_keys(endpoint_url: str) -> List[str]:
    """Candidate ModelEndpoint.base_url keys for a runtime chat URL."""
    raw = (endpoint_url or "").strip()
    keys: List[str] = []

    def add(value: str):
        value = (value or "").strip()
        if value and value not in keys:
            keys.append(value)
        trimmed = value.rstrip("/")
        if trimmed and trimmed not in keys:
            keys.append(trimmed)
        if trimmed and f"{trimmed}/" not in keys:
            keys.append(f"{trimmed}/")

    add(raw)
    try:
        from src.endpoint_resolver import normalize_base
        add(normalize_base(raw))
    except Exception:
        pass
    return keys


def _lookup_endpoint_supports(endpoint_url: str, lookup_keys=None) -> Optional[bool]:
    """Read the per-endpoint ``supports_tools`` override.

    Kept synchronous so callers can run it via ``asyncio.to_thread`` and avoid
    blocking the event loop on a database query. ``lookup_keys`` lets callers
    inject the key resolver (tests monkeypatch it).
    """
    from core.database import SessionLocal, ModelEndpoint

    keys = (lookup_keys or _endpoint_lookup_keys)(endpoint_url)
    db = SessionLocal()
    try:
        for key in keys:
            ep = db.query(ModelEndpoint).filter(ModelEndpoint.base_url == key).first()
            if ep is not None:
                return ep.supports_tools
        return None
    finally:
        db.close()

# Admin tool keywords — if the last user message contains any of these, include admin tools
