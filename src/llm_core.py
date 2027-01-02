# src/llm_core.py
import httpx
import asyncio
import time
import json
import logging
import hashlib
import threading
import re
import os
from contextlib import aclosing, asynccontextmanager
from fastapi import HTTPException
from typing import Optional, Dict, List, Tuple, Callable
from src.model_context import get_context_length, is_local_endpoint

from src.llm.errors import (
    _format_chatgpt_subscription_error,
    _format_upstream_error,
    _provider_label,
)
from src.llm.messages import (
    _REFERENCE_CONTEXT_BOUNDARY,
    _as_content_blocks,
    _coerce_headers,
    _consolidate_system_messages,
    _is_untrusted_context_content,
    _prepare_messages,
    _sanitize_llm_messages,
)
from src.llm.payloads import (
    _FIXED_TEMPERATURE_MODELS,
    _MAX_COMPLETION_TOKENS_MODELS,
    _MISTRAL_REASONING_EFFORT,
    _THINKING_MODEL_PATTERNS,
    _anthropic_rejects_temperature,
    _build_anthropic_headers,
    _build_anthropic_payload,
    _build_chatgpt_responses_payload,
    _build_ollama_payload,
    _chatgpt_subscription_instructions,
    _convert_openai_content_to_anthropic,
    _message_content_as_text,
    _moonshot_rejects_custom_temperature,
    _normalize_mistral_content,
    _ollama_normalize_messages,
    _ollama_normalize_tool_messages,
    _omit_temperature,
    _parse_anthropic_response,
    _parse_ollama_response,
    _restricts_temperature,
    _supports_thinking,
    _uses_max_completion_tokens,
)
from src.llm.providers import (
    ANTHROPIC_MODELS,
    KIMI_CODE_USER_AGENT,
    KIMI_CODE_USER_AGENTS,
    _host_match,
    _is_kimi_code_access_denied,
    _is_kimi_code_url,
    _is_ollama_native_url,
    _is_ollama_openai_compat_url,
    _kimi_code_base_key,
    _kimi_code_ua_cache,
    _kimi_code_ua_candidates,
    _model_list_base,
    _normalize_anthropic_url,
    _normalize_chatgpt_subscription_url,
    _normalize_ollama_url,
    _normalize_openai_chat_url,
    _ollama_api_root,
    _provider_headers,
    _remember_kimi_code_user_agent,
    apply_kimi_code_headers,
    apply_kimi_code_headers_async,
    httpx_get_kimi_aware,
    httpx_post_kimi_aware,
    httpx_post_kimi_aware_async,
)
from src.llm.streaming import (
    _DEGENERATE_WORD_RE,
    _HARMONY_MARKER_RE,
    _HARMONY_MARKERS,
    _HARMONY_MAX_MARKER_LEN,
    _VISIBLE_CHAT_TEMPLATE_ARTIFACT_RE,
    _DegenerateStreamGuard,
    _HarmonyStreamRouter,
    _harmony_suffix_hold_len,
    _stream_delta_event,
    _strip_visible_chat_template_artifacts,
)

logger = logging.getLogger(__name__)


class LLMConfig:
    """Configuration constants for LLM operations."""
    DEFAULT_TIMEOUT = 30
    DEFAULT_TEMPERATURE = 1.0
    DEFAULT_MAX_TOKENS = 0
    MAX_RETRIES = 3
    RETRY_DELAY = 10
    STREAM_TIMEOUT = 300
    # TCP+TLS connect budget for a SINGLE attempt. The old hard-coded 3.0s
    # assumed LAN/Tailscale peers ('SYN in <100ms'); it is too tight for public
    # cloud endpoints (offshore APIs take ~0.5-1.5s cold, with jitter), so a
    # brief blip on the first connect of an idle chat surfaced as a 503 on the
    # streaming path (which, unlike llm_call, does not retry the connect). A
    # genuinely dead upstream stays bounded by the dead-host cooldown. Override
    # with env LLM_CONNECT_TIMEOUT (seconds).
    CONNECT_TIMEOUT = float(os.getenv('LLM_CONNECT_TIMEOUT', '10') or '10')


def _call_timeout(read_timeout) -> httpx.Timeout:
    """Per-request timeout for non-streaming LLM calls (connect from config)."""
    return httpx.Timeout(connect=LLMConfig.CONNECT_TIMEOUT, read=float(read_timeout), write=10.0, pool=5.0)


def _stream_timeout(read_timeout) -> httpx.Timeout:
    """Per-request timeout for streaming LLM calls (connect from config)."""
    return httpx.Timeout(connect=LLMConfig.CONNECT_TIMEOUT, read=float(read_timeout), write=30.0, pool=5.0)


_LOCAL_MODEL_LOCK = asyncio.Lock()
_LOCAL_MODEL_WAITING_FOREGROUND = 0
_LOCAL_MODEL_CURRENT: Dict[str, object] = {}


def _local_model_gate_enabled() -> bool:
    return os.getenv("ZEPHYRUS_LOCAL_MODEL_GATE", "true").lower() not in {"0", "false", "no", "off"}


def _gate_workload(workload: Optional[str]) -> str:
    return "background" if str(workload or "").lower() == "background" else "foreground"


@asynccontextmanager
async def _local_model_slot(target_url: str, model: str, workload: Optional[str] = None):
    """Serialize local model traffic, with foreground chat taking priority.

    Most local servers expose one GPU/CPU generation pipe even when their HTTP
    API accepts multiple requests. Letting scheduled email/tasks and foreground
    chat hit that pipe together creates the user-visible "streams crossed" and
    "prompt waited behind a task" failure mode. Cloud providers are left alone.
    """
    if not _local_model_gate_enabled() or not is_local_endpoint(target_url):
        yield
        return

    global _LOCAL_MODEL_WAITING_FOREGROUND
    kind = _gate_workload(workload)
    current_task = asyncio.current_task()
    if kind == "foreground":
        _LOCAL_MODEL_WAITING_FOREGROUND += 1
        current = dict(_LOCAL_MODEL_CURRENT)
        if current.get("workload") == "background":
            task = current.get("task")
            if isinstance(task, asyncio.Task) and not task.done():
                logger.info(
                    "[model-gate] cancelling background local model call for foreground request model=%s",
                    model,
                )
                task.cancel()
    else:
        # Background work should not jump in while the browser/chat is active
        # or while a foreground request is waiting to acquire the local model.
        try:
            from src.interactive_gate import has_foreground_activity
        except Exception:
            has_foreground_activity = lambda: False  # type: ignore
        while _LOCAL_MODEL_WAITING_FOREGROUND > 0 or has_foreground_activity():
            await asyncio.sleep(0.25)

    acquired = False
    try:
        await _LOCAL_MODEL_LOCK.acquire()
        acquired = True
        if kind == "foreground":
            _LOCAL_MODEL_WAITING_FOREGROUND = max(0, _LOCAL_MODEL_WAITING_FOREGROUND - 1)
        _LOCAL_MODEL_CURRENT.clear()
        _LOCAL_MODEL_CURRENT.update({
            "task": current_task,
            "workload": kind,
            "url": target_url,
            "model": model,
            "started": time.time(),
        })
        yield
    finally:
        if kind == "foreground":
            _LOCAL_MODEL_WAITING_FOREGROUND = max(0, _LOCAL_MODEL_WAITING_FOREGROUND - 1)
        if acquired and _LOCAL_MODEL_LOCK.locked():
            owner = _LOCAL_MODEL_CURRENT.get("task")
            if owner is current_task:
                _LOCAL_MODEL_CURRENT.clear()
            _LOCAL_MODEL_LOCK.release()







# Cache for LLM responses
def _get_cache_key(url: str, model: str, messages: List[Dict], 
                   temperature: float, max_tokens: int,
                   response_format: Optional[Dict] = None) -> str:
    """Generate cache key for LLM requests."""
    hashable_messages = []
    for msg in messages:
        sorted_items = tuple(sorted(msg.items()))
        hashable_messages.append(sorted_items)
    
    content = json.dumps({
        'url': url,
        'model': model, 
        'messages': hashable_messages,
        'temp': temperature,
        'max_tokens': max_tokens,
        'response_format': response_format,
    }, sort_keys=True)
    return hashlib.sha256(content.encode()).hexdigest()

_response_cache = {}

# Dead-host cooldown: maps host (scheme://host:port) -> unix ts when cooldown expires.
# When a connect to a host fails, we mark it dead for DEAD_HOST_COOLDOWN seconds so
# subsequent calls fail instantly instead of waiting on the connect timeout. Keeps
# one unreachable upstream from jamming chat across the rest of the app.
#
# But a SINGLE transient blip (local model briefly busy, a momentary
# Tailscale hiccup) used to trip a full 60s lockout — the user saw a
# 503 and thought the model died when it was fine a second later. So:
#   - require FAIL_THRESHOLD consecutive failures before cooling
#   - shorter cooldown so recovery is quick
#   - any success resets the failure counter immediately
DEAD_HOST_COOLDOWN = 20.0
_HOST_FAIL_THRESHOLD = 2
_dead_hosts: Dict[str, float] = {}
_host_fails: Dict[str, int] = {}
# Guards the two maps above. The synchronous llm_call() runs inside FastAPI's
# threadpool (sync routes such as /sessions/auto-sort) while llm_call_async()
# runs on the event loop, so these maps are mutated from multiple OS threads.
# Without the lock the get()+1+set on _host_fails is a read-modify-write that
# loses failure counts under concurrent connect errors (issue #659).
_host_health_lock = threading.Lock()
_model_activity: Dict[str, float] = {}
















def _model_activity_key(url: str, model: str) -> str:
    return f"{(url or '').strip()}|{(model or '').strip()}"

def _same_model_identity(left: str, right: str) -> bool:
    return (left or "").strip().lower() == (right or "").strip().lower()

def note_model_activity(url: str, model: str):
    """Record that a real upstream request used this endpoint/model."""
    if not url or not model:
        return
    _model_activity[_model_activity_key(url, model)] = time.time()

def seconds_since_model_activity(url: str, model: str) -> Optional[float]:
    """Seconds since the endpoint/model was last used in this process."""
    ts = _model_activity.get(_model_activity_key(url, model))
    if not ts:
        return None
    return max(0.0, time.time() - ts)

def _host_key(url: str) -> str:
    from urllib.parse import urlsplit
    s = urlsplit(url)
    return f"{s.scheme}://{s.netloc}" if s.scheme and s.netloc else url

def _is_host_dead(url: str) -> bool:
    key = _host_key(url)
    with _host_health_lock:
        exp = _dead_hosts.get(key)
        if exp is None:
            return False
        if time.time() >= exp:
            _dead_hosts.pop(key, None)
            return False
        return True

def _mark_host_dead(url: str) -> bool:
    """Record a connect failure. Only actually cools the host after
    _HOST_FAIL_THRESHOLD consecutive failures. Returns True if the host
    is now cooled (so callers can log accurately), False if it's still
    within its allowed-failure grace."""
    key = _host_key(url)
    with _host_health_lock:
        n = _host_fails.get(key, 0) + 1
        _host_fails[key] = n
        if n >= _HOST_FAIL_THRESHOLD:
            _dead_hosts[key] = time.time() + DEAD_HOST_COOLDOWN
            return True
        return False

def _clear_host_dead(url: str) -> None:
    key = _host_key(url)
    with _host_health_lock:
        _dead_hosts.pop(key, None)
        _host_fails.pop(key, None)


# Shared async HTTP client. Reusing one client keeps connections warm:
# repeat calls to api.anthropic.com / api.openai.com / openrouter skip the
# 100-500ms TCP+TLS handshake. Lazy init so we bind to the running event loop.
_http_client: Optional[httpx.AsyncClient] = None
_http_limits = httpx.Limits(max_connections=100, max_keepalive_connections=30, keepalive_expiry=30.0)

def _get_http_client() -> httpx.AsyncClient:
    """Return process-wide AsyncClient. Per-request timeout is passed at call time."""
    global _http_client
    if _http_client is None or _http_client.is_closed:
        from src.tls_overrides import llm_verify
        _http_client = httpx.AsyncClient(
            limits=_http_limits, http2=False, verify=llm_verify(),
        )
    return _http_client

def _get_cached_response(cache_key: str) -> Optional[str]:
    """Get cached response if it exists."""
    return _response_cache.get(cache_key)

def _set_cached_response(cache_key: str, response: str) -> None:
    """Store response in cache."""
    if len(_response_cache) > 128:
        keys_to_remove = list(_response_cache.keys())[:64]
        for key in keys_to_remove:
            # pop(), not del: another thread (sync llm_call runs in FastAPI's
            # threadpool) may have already evicted the same snapshotted key,
            # and del would raise KeyError mid-eviction (issue #659).
            _response_cache.pop(key, None)
    _response_cache[cache_key] = response

# ── Anthropic native API adapter ──













































def _detect_provider(url: str) -> str:
    """Detect the API provider from a configured endpoint URL.

    Matches on hostname (exact or subdomain) rather than substring, so a URL
    that merely contains a provider's domain in its path or query — or a
    look-alike host such as ``anthropic.com.example`` — is not misclassified.
    Unknown hosts fall back to the OpenAI-compatible default, which the
    majority of providers implement.
    """
    if _is_ollama_native_url(url):
        return "ollama"
    if _host_match(url, "anthropic.com"):
        return "anthropic"
    if _host_match(url, "opencode.ai/zen/go"):
        return "opencode-go"
    if _host_match(url, "opencode.ai/zen"):
        return "opencode-zen"
    if _host_match(url, "openrouter.ai"):
        return "openrouter"
    if _host_match(url, "groq.com"):
        return "groq"
    if _host_match(url, "nvidia.com"):
        return "nvidia"
    if _host_match(url, "moonshot.ai") or _host_match(url, "moonshot.cn"):
        return "moonshot"
    from src.chatgpt_subscription import is_chatgpt_subscription_base
    if is_chatgpt_subscription_base(url):
        return "chatgpt-subscription"
    from src.copilot import is_copilot_base
    if is_copilot_base(url):
        return "copilot"
    if _host_match(url, "cerebras.ai"):
        return "cerebras"
    if _host_match(url, "mistral.ai"):
        return "mistral"
    return "openai"


def _provider_supports_thinking_false(
    provider: str, url: str, model: Optional[str] = None,
) -> bool:
    """Return True for providers that accept top-level ``thinking: false``.

    Sarvam and DeepSeek support it; generic OpenAI-compatible endpoints and
    OpenAI itself reject unknown payload fields, so leave them untouched.
    """
    if provider in {"deepseek", "sarvam"}:
        return True
    if _host_match(url, "deepseek.com", "sarvam.ai"):
        return True
    model_l = str(model or "").lower()
    if provider == "openrouter" and (
        model_l.startswith("deepseek/") or model_l.startswith("sarvamai/")
    ):
        return True
    return False


def _is_self_hosted_openai_compatible(url: str) -> bool:
    """True for custom/local OpenAI-compatible servers (llama.cpp, LM Studio,
    vLLM, text-generation-webui, etc.) as opposed to cloud APIs.

    Used to gate llama.cpp-server-specific payload extras (``session_id``,
    ``cache_prompt``) used for KV-cache slot affinity (issue #2927). Strict
    cloud providers reject unrecognized top-level fields (api.openai.com
    returns 400, Mistral returns 422 "extra_forbidden", issue #3793), and any
    unknown OpenAI-compatible host used to be treated as self-hosted, so those
    fields leaked to every strict provider added as a custom endpoint.

    A server only counts as self-hosted when it also resolves as local:
    loopback/private/tailscale host, or the endpoint explicitly configured
    with kind "local". A self-hosted server exposed via a public hostname
    loses the affinity hint unless its endpoint kind is set to "local" -
    a lost perf hint, versus a hard 4xx on every request the other way.
    """
    if _detect_provider(url) != "openai" or _host_match(url, "openai.com"):
        return False
    from src.model_context import is_local_endpoint
    return is_local_endpoint(url)


def _apply_local_cache_affinity(payload: Dict, url: str, session_id: Optional[str]) -> None:
    """Add llama.cpp-server slot-affinity hints to an outgoing payload, in place.

    As diagnosed in issue #2927, llama.cpp assigns requests to processing
    slots via LRU when no stable identifier is present ("session_id=<empty>
    server-selected (LCP/LRU)"), which means consecutive turns of the same
    chat can land on different slots and lose their cached prefix entirely.
    Sending a stable ``session_id`` (derived from the Zephyrus session) lets
    the server keep routing the same conversation to the same slot, and
    ``cache_prompt: true`` asks it to retain/reuse the prefix it already has.

    Both fields are llama.cpp / LM Studio extensions to the OpenAI schema; we
    only set them for self-hosted OpenAI-compatible endpoints (never
    api.openai.com or other cloud providers, which reject unrecognized
    top-level request fields).
    """
    if not session_id:
        return
    if not _is_self_hosted_openai_compatible(url):
        return
    payload.setdefault("session_id", str(session_id))
    payload.setdefault("cache_prompt", True)


def _is_local_minimax_mlx_request(url: str, model: str) -> bool:
    """Local MLX MiniMax-family endpoints need conservative sampling defaults.

    The OpenAI-compatible MLX server accepts repetition/frequency penalties.
    Some large quantized MiniMax/MoE ports otherwise fall into visible reasoning
    loops ("Also be...", "No.", etc.) even for trivial prompts.
    """
    if not model:
        return False
    m = model.lower()
    if "minimax" not in m and "mini-max" not in m:
        return False
    try:
        from src.model_context import is_local_endpoint
        return is_local_endpoint(url)
    except Exception:
        return False


def _apply_local_generation_stability(payload: Dict, url: str, model: str) -> None:
    if not _is_local_minimax_mlx_request(url, model):
        return
    if "temperature" in payload:
        try:
            # MiniMax MLX quantized ports are very sensitive to chat/agent
            # harness size. Character presets can ask for a warmer voice, but
            # local MiniMax needs a final compatibility clamp or trivial
            # prompts can fall into visible reasoning/repetition loops.
            payload["temperature"] = min(float(payload.get("temperature") or 0.2), 0.2)
        except (TypeError, ValueError):
            payload["temperature"] = 0.2
    payload.setdefault("top_p", 0.9)
    payload.setdefault("top_k", 20)
    payload.setdefault("repetition_penalty", 1.12)
    payload.setdefault("repetition_context_size", 256)
    payload.setdefault("frequency_penalty", 0.08)
    payload.setdefault("frequency_context_size", 256)
    payload.setdefault("presence_penalty", 0.02)
    payload.setdefault("presence_context_size", 256)
    payload.setdefault("stop", ["<|im_end|>", "<|endoftext|>", "</s>"])
    # A max_tokens of 0 means "server default/unbounded" for many local
    # endpoints. Keep simple chats from running forever when the model loops.
    if not payload.get("max_tokens") and not payload.get("max_completion_tokens"):
        payload["max_tokens"] = 2048
























































def _parse_model_cache(raw) -> List[str]:
    if not raw:
        return []
    try:
        models = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return []
    if not isinstance(models, list):
        return []
    out = []
    seen = set()
    for item in models:
        mid = str(item or "").strip()
        if not mid or mid in seen:
            continue
        out.append(mid)
        seen.add(mid)
    return out


def _configured_cached_model_ids(
    endpoint_url: str,
    *,
    owner: Optional[str] = None,
    endpoint_id: Optional[str] = None,
) -> List[str]:
    """Return cached models for a configured endpoint matching endpoint_url."""
    target = _model_list_base(endpoint_url)
    if not target:
        return []
    try:
        from src.database import SessionLocal, ModelEndpoint
    except Exception:
        return []
    db = SessionLocal()
    try:
        q = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True)
        if endpoint_id:
            q = q.filter(ModelEndpoint.id == endpoint_id)
        if owner:
            from src.auth_helpers import owner_filter
            q = owner_filter(q, ModelEndpoint, owner)
        rows = q.all()
        for ep in rows:
            if _model_list_base(getattr(ep, "base_url", "")) != target:
                continue
            models = _parse_model_cache(getattr(ep, "cached_models", None) or getattr(ep, "models", None))
            if not models:
                continue
            hidden = set(_parse_model_cache(getattr(ep, "hidden_models", None)))
            return [m for m in models if m not in hidden]
    except Exception:
        return []
    finally:
        try:
            db.close()
        except Exception:
            pass
    return []


def list_model_ids(
    base_chat_url: str,
    timeout: int = LLMConfig.DEFAULT_TIMEOUT,
    headers: Optional[Dict] = None,
    *,
    owner: Optional[str] = None,
    endpoint_id: Optional[str] = None,
) -> List[str]:
    """List available model IDs from an endpoint."""
    cached = _configured_cached_model_ids(base_chat_url, owner=owner, endpoint_id=endpoint_id)
    if cached:
        return cached
    provider = _detect_provider(base_chat_url)
    if provider == "anthropic":
        return list(ANTHROPIC_MODELS)
    try:
        h = {}
        if headers:
            h.update(headers)
        if provider == "ollama":
            models_url = _ollama_api_root(base_chat_url) + "/tags"
        else:
            from src.endpoint_resolver import build_models_url

            models_url = build_models_url(base_chat_url)
        r = httpx_get_kimi_aware(models_url, h, timeout=timeout)
        r.raise_for_status()
        data = r.json()
        # Some OpenAI-compatible APIs (e.g. Together) return a bare list here.
        items = data if isinstance(data, list) else (data.get("data") or [])
        model_ids = [m.get("id") for m in items if isinstance(m, dict) and m.get("id")]
        if not model_ids and isinstance(data, dict):
            model_ids = [
                m.get("name") or m.get("model")
                for m in (data.get("models") or [])
                if m.get("name") or m.get("model")
            ]
        return model_ids
    except Exception:
        try:
            if ":11434" in base_chat_url or "ollama" in base_chat_url.lower():
                root = base_chat_url.replace("/v1/chat/completions", "").replace("/chat/completions", "").rstrip("/")
                r = httpx.get(root + "/api/tags", timeout=timeout)
                r.raise_for_status()
                return [m.get("name") or m.get("model") for m in (r.json().get("models") or []) if m.get("name") or m.get("model")]
        except Exception as e:
            logger.warning("Failed to fetch model list from configured endpoint", exc_info=e)
        return []

def normalize_model_id(
    endpoint_url: str,
    requested: str,
    timeout: int = LLMConfig.DEFAULT_TIMEOUT,
    *,
    owner: Optional[str] = None,
    endpoint_id: Optional[str] = None,
) -> Optional[str]:
    """Normalize a model ID to match available models."""
    avail = list_model_ids(endpoint_url, timeout, owner=owner, endpoint_id=endpoint_id)
    if not avail:
        return None
    if requested in avail:
        return requested
    import os as _os
    req_base = _os.path.basename(requested.rstrip("/"))
    for a in avail:
        if _os.path.basename(a.rstrip("/")) == req_base:
            return a
    return None

# ── Request building ──────────────────────────────────────────────────────
def _build_openai_chat_payload(
    model: str,
    messages: List[Dict],
    temperature: float,
    max_tokens: int,
    *,
    provider: str,
    url: str,
    target_url: str,
    response_format: Optional[Dict] = None,
    session_id: Optional[str] = None,
    suppress_ollama_thinking: bool = False,
    apply_cache_affinity: bool = False,
) -> Dict:
    """Build an OpenAI-compatible chat payload with provider-specific tweaks."""
    payload: Dict = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
    }
    if _omit_temperature(provider, model):
        payload.pop("temperature", None)
    if max_tokens and max_tokens > 0:
        tok_key = "max_completion_tokens" if _uses_max_completion_tokens(model) else "max_tokens"
        payload[tok_key] = max_tokens
    if suppress_ollama_thinking and _is_ollama_openai_compat_url(url) and _supports_thinking(model):
        payload["think"] = False
    if provider == "mistral" and _supports_thinking(model):
        payload["reasoning_effort"] = _MISTRAL_REASONING_EFFORT
    if response_format:
        payload["response_format"] = response_format
    if apply_cache_affinity:
        _apply_local_cache_affinity(payload, url, session_id)
    _apply_local_generation_stability(payload, target_url, model)
    return payload


def _build_nonstream_request(
    url: str,
    model: str,
    messages: List[Dict],
    temperature: float,
    max_tokens: int,
    headers: Optional[Dict],
    *,
    response_format: Optional[Dict] = None,
    session_id: Optional[str] = None,
    async_path: bool = False,
) -> Tuple[str, str, Dict[str, str], Dict]:
    """Return ``(provider, target_url, headers, payload)`` for a non-stream call."""
    headers = _coerce_headers(headers)
    provider = _detect_provider(url)

    if provider == "anthropic":
        target_url = _normalize_anthropic_url(url)
        h = _build_anthropic_headers(headers)
        payload = _build_anthropic_payload(model, messages, temperature, max_tokens)
    elif provider == "ollama":
        target_url = _normalize_ollama_url(url)
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        payload = _build_ollama_payload(
            model, messages, temperature, max_tokens,
            stream=False, num_ctx=get_context_length(url, model),
        )
    else:
        target_url = _normalize_openai_chat_url(url)
        h = _provider_headers(provider, headers)
        if provider == "copilot":
            from src.copilot import apply_request_headers
            apply_request_headers(h, messages)
        payload = _build_openai_chat_payload(
            model, messages, temperature, max_tokens,
            provider=provider, url=url, target_url=target_url,
            response_format=response_format,
            session_id=session_id,
            suppress_ollama_thinking=async_path,
            apply_cache_affinity=async_path,
        )
    return provider, target_url, h, payload


def _build_stream_request(
    url: str,
    model: str,
    messages: List[Dict],
    temperature: float,
    max_tokens: int,
    headers: Optional[Dict],
    tools: Optional[List[Dict]],
    session_id: Optional[str],
    tool_choice_none: bool,
    disable_thinking: bool = False,
) -> Tuple[str, str, Dict[str, str], Dict]:
    """Return ``(provider, target_url, headers, payload)`` for a streaming call."""
    headers = _coerce_headers(headers)
    provider = _detect_provider(url)

    if provider == "anthropic":
        target_url = _normalize_anthropic_url(url)
        h = _build_anthropic_headers(headers)
        payload = _build_anthropic_payload(
            model, messages, temperature, max_tokens, stream=True, tools=tools
        )
    elif provider == "ollama":
        target_url = _normalize_ollama_url(url)
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        payload = _build_ollama_payload(
            model, messages, temperature, max_tokens,
            stream=True, tools=tools, num_ctx=get_context_length(url, model),
        )
    elif provider == "chatgpt-subscription":
        target_url = _normalize_chatgpt_subscription_url(url)
        h = _provider_headers(provider, headers)
        payload = _build_chatgpt_responses_payload(
            model, messages, temperature, max_tokens, stream=True
        )
    else:
        target_url = _normalize_openai_chat_url(url)
        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "stream": True,
        }
        if _omit_temperature(provider, model):
            payload.pop("temperature", None)
        if provider not in {"openrouter", "groq"}:
            payload["stream_options"] = {"include_usage": True}
        if max_tokens and max_tokens > 0:
            tok_key = "max_completion_tokens" if _uses_max_completion_tokens(model) else "max_tokens"
            payload[tok_key] = max_tokens
        if tools:
            payload["tools"] = tools
        elif tool_choice_none:
            payload["tool_choice"] = "none"
        # Mistral thinking-capable models — send reasoning_effort so Mistral
        # activates thinking mode and returns structured reasoning_content.
        if provider == "mistral" and _supports_thinking(model):
            payload["reasoning_effort"] = _MISTRAL_REASONING_EFFORT
        # Ollama's OpenAI-compat /v1 endpoint swallows tool calls inside
        # <think> blocks for thinking models; suppress thinking there.
        if _is_ollama_openai_compat_url(url) and _supports_thinking(model):
            payload["think"] = False
        # Subagents ask for this: a reasoning model can spend its whole output
        # budget on a planning loop and never answer. Only providers known to
        # accept `thinking: false` may receive it; strict OpenAI-compatible
        # servers reject unknown top-level fields.
        if disable_thinking and _provider_supports_thinking_false(
            provider, url, model,
        ):
            payload["thinking"] = False
        _apply_local_cache_affinity(payload, url, session_id)
        _apply_local_generation_stability(payload, target_url, model)
        h = _provider_headers(provider, headers)
        if provider == "copilot":
            from src.copilot import apply_request_headers
            apply_request_headers(h, messages)
    return provider, target_url, h, payload


# ── Response parsing ──────────────────────────────────────────────────────
def _parse_provider_response(provider: str, data: dict) -> str:
    """Extract assistant text from a provider response payload."""
    if provider == "anthropic":
        return _parse_anthropic_response(data)
    if provider == "ollama":
        return _parse_ollama_response(data)
    msg = data["choices"][0]["message"]
    content = msg.get("content")
    if isinstance(content, list):
        # Mistral structured content — extract thinking + text
        text_part, thinking_part = _normalize_mistral_content(content)
        if thinking_part:
            return thinking_part + "\n\n" + (text_part or "")
        return text_part or msg.get("reasoning_content") or ""
    return content or msg.get("reasoning_content") or ""


def _extract_usage(provider: str, data: dict) -> Dict[str, int]:
    """Normalize provider usage counters to prompt/completion tokens."""
    if provider == "anthropic":
        usage = data.get("usage") or {}
        return {
            "prompt_tokens": usage.get("input_tokens", 0),
            "completion_tokens": usage.get("output_tokens", 0),
        }
    if provider == "ollama":
        return {
            "prompt_tokens": data.get("prompt_eval_count", 0),
            "completion_tokens": data.get("eval_count", 0),
        }
    usage = data.get("usage") or {}
    return {
        "prompt_tokens": usage.get("prompt_tokens", 0),
        "completion_tokens": usage.get("completion_tokens", 0),
    }


def _reserve_nonstream(messages, max_tokens):
    from src.turn_budget import current_budget

    budget = current_budget.get()
    if budget is None:
        return None
    # Never cache a shortened result under the original request's cache key.
    reservation = budget.reserve(messages, None, max_tokens, require_full=True)
    if reservation is None:
        raise HTTPException(429, "Shared turn token budget exhausted")
    return reservation


def llm_call(url: str, model: str, messages: List[Dict], temperature: float = LLMConfig.DEFAULT_TEMPERATURE,
             max_tokens: int = LLMConfig.DEFAULT_MAX_TOKENS, headers: Optional[Dict] = None, 
             timeout: int = LLMConfig.DEFAULT_TIMEOUT, prompt_type: Optional[str] = None) -> str:
    """Synchronous LLM call with optional prompt type enhancement."""
    messages_copy = _prepare_messages(messages)

    cache_key = _get_cache_key(url, model, messages_copy, temperature, max_tokens)
    cached_response = _get_cached_response(cache_key)
    if cached_response:
        logger.debug(f"Returning cached response for key: {cache_key}")
        return cached_response

    provider, target_url, h, payload = _build_nonstream_request(
        url, model, messages_copy, temperature, max_tokens, headers,
    )
    reservation = _reserve_nonstream(messages_copy, max_tokens)
    try:
        try:
            note_model_activity(target_url, model)
            r = httpx_post_kimi_aware(target_url, h, json=payload, timeout=timeout)
        except Exception as e:
            raise HTTPException(502, f"POST {target_url} failed: {e}")
        if not r.is_success:
            raise HTTPException(502, f"Upstream {target_url} -> {r.status_code}: {r.text}")
        data = r.json()
        try:
            response = _parse_provider_response(provider, data)
            if reservation:
                reservation.nonstream_result(_extract_usage(provider, data), response)
            _set_cached_response(cache_key, response)
            return response
        except Exception:
            raise HTTPException(502, f"Unexpected schema from {target_url}: {str(data)[:400]}")
    finally:
        if reservation:
            reservation.settle()


def _dedupe_candidates(candidates):
    """Filter malformed entries and drop a later repeat of an already-seen
    ``(url, model)`` route, preserving order (first occurrence wins).

    The chain is the primary target followed by the configured fallbacks, so a
    fallback that repeats the session's current model — a common misconfiguration,
    since callers prepend the live ``(url, model)`` to ``default_model_fallbacks``
    — would otherwise make the chain re-attempt the very route that just failed:
    a wasted round-trip plus a spurious ``fallback`` notice for a switch that did
    not happen. Headers are not part of the key; the first tuple (with its
    headers) is the one kept.
    """
    seen = set()
    out = []
    for c in candidates or []:
        if not c or not c[0] or not c[1]:
            continue
        key = (c[0], c[1])
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
    return out


def llm_call_with_fallback(candidates, messages, **kwargs) -> str:
    """Sync `llm_call` with an ordered fallback chain.

    `candidates` is a list of (url, model, headers). The first one that returns
    without an exception wins. Connection / 5xx-style failures fall through to
    the next candidate. The dead-host cooldown inside `llm_call` makes repeat
    attempts at an offline primary effectively free.
    """
    cands = _dedupe_candidates(candidates)
    if not cands:
        raise HTTPException(503, "No model endpoint configured")
    last_err = None
    for i, (url, model, headers) in enumerate(cands):
        try:
            return llm_call(url, model, messages, headers=headers, **kwargs)
        except Exception as e:
            last_err = e
            tag = "primary" if i == 0 else "candidate"
            logger.warning(f"[fallback] {tag} {model} failed ({type(e).__name__}); trying next")
            continue
    raise last_err if last_err else HTTPException(503, "All fallback candidates failed")


async def llm_call_async_with_fallback(candidates, messages, **kwargs) -> str:
    """Async variant of `llm_call_with_fallback` — same semantics."""
    cands = _dedupe_candidates(candidates)
    if not cands:
        raise HTTPException(503, "No model endpoint configured")
    last_err = None
    for i, (url, model, headers) in enumerate(cands):
        try:
            return await llm_call_async(url, model, messages, headers=headers, **kwargs)
        except Exception as e:
            last_err = e
            tag = "primary" if i == 0 else "candidate"
            logger.warning(f"[fallback] {tag} {model} failed ({type(e).__name__}); trying next")
            continue
    raise last_err if last_err else HTTPException(503, "All fallback candidates failed")


async def llm_call_async(
    url: str,
    model: str,
    messages: List[Dict],
    temperature: float = LLMConfig.DEFAULT_TEMPERATURE,
    max_tokens: int = LLMConfig.DEFAULT_MAX_TOKENS,
    headers: Optional[Dict] = None,
    timeout: int = LLMConfig.STREAM_TIMEOUT,
    max_retries: int = LLMConfig.MAX_RETRIES,
    prompt_type: Optional[str] = None,
    session_id: Optional[str] = None,
    workload: str = "foreground",
    response_format: Optional[Dict] = None,
    usage_callback: Optional[Callable[[Dict], None]] = None,
) -> str:
    """Asynchronous LLM call using httpx with connection pooling, timeout, retry logic, and performance logging."""
    provider = _detect_provider(url)
    messages_copy = _prepare_messages(messages)

    cache_key = _get_cache_key(
        url, model, messages_copy, temperature, max_tokens, response_format
    )
    cached_response = _get_cached_response(cache_key)
    if cached_response:
        logger.debug(f"Returning cached response for key: {cache_key}")
        return cached_response

    if provider == "chatgpt-subscription":
        # ChatGPT/Codex requires streamed Responses requests even for callers
        # that want a plain string (auto-title, memory extraction, etc.).
        # Reuse stream_llm's validated Codex SSE path and collect deltas.
        parts: List[str] = []
        async for chunk in stream_llm(
            url,
            model,
            messages_copy,
            temperature=temperature,
            max_tokens=max_tokens,
            headers=headers,
            timeout=timeout,
            workload=workload,
        ):
            event_is_error = False
            for line in str(chunk).splitlines():
                if line.startswith("event:"):
                    event_is_error = line[6:].strip() == "error"
                    continue
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if not raw:
                    continue
                if raw == "[DONE]":
                    response = "".join(parts)
                    _set_cached_response(cache_key, response)
                    return response
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if event_is_error or data.get("error") or (data.get("status") and data.get("text")):
                    status = int(data.get("status") or 502)
                    text = data.get("text") or data.get("error") or "ChatGPT Subscription request failed"
                    raise HTTPException(status, text)
                _usage = (
                    data.get("data")
                    if data.get("type") == "usage" and isinstance(data.get("data"), dict)
                    else (data.get("usage") or (data.get("response") or {}).get("usage"))
                )
                if _usage and usage_callback:
                    try:
                        usage_callback(_usage)
                    except Exception:
                        logger.debug("usage_callback failed", exc_info=True)
                delta = data.get("delta")
                if isinstance(delta, str):
                    parts.append(delta)
        response = "".join(parts)
        _set_cached_response(cache_key, response)
        return response

    provider, target_url, h, payload = _build_nonstream_request(
        url, model, messages_copy, temperature, max_tokens, headers,
        response_format=response_format,
        session_id=session_id,
        async_path=True,
    )

    if _is_host_dead(target_url):
        raise HTTPException(503, f"Upstream {_host_key(target_url)} marked unreachable (cooldown active)")

    call_timeout = _call_timeout(timeout)
    attempt = 0
    while attempt < max_retries:
        attempt += 1
        reservation = None
        start = time.time()
        try:
            async with _local_model_slot(target_url, model, workload):
                reservation = _reserve_nonstream(messages_copy, max_tokens)
                note_model_activity(target_url, model)
                client = _get_http_client()
                r = await httpx_post_kimi_aware_async(client, target_url, h, json=payload, timeout=call_timeout)
            duration = time.time() - start
            if not r.is_success:
                friendly = _format_upstream_error(r.status_code, r.text, target_url)
                logger.warning(
                    f"LLM async call to {target_url} failed in {duration:.2f}s "
                    f"(attempt {attempt}): HTTP {r.status_code} {friendly}"
                )
                if (r.status_code == 429 or r.status_code == 408 or r.status_code >= 500) and attempt < max_retries:
                    if reservation:
                        reservation.settle()
                    await asyncio.sleep(LLMConfig.RETRY_DELAY * attempt)
                    continue
                raise HTTPException(r.status_code, friendly)
            logger.info(f"LLM async call to {target_url} succeeded in {duration:.2f}s (attempt {attempt})")
            _clear_host_dead(target_url)
            data = r.json()
            try:
                response = _parse_provider_response(provider, data)
                _usage = _extract_usage(provider, data)
                if reservation:
                    reservation.nonstream_result(_usage, response)
                if usage_callback and any(_usage.values()):
                    try:
                        usage_callback(_usage)
                    except Exception:
                        logger.debug("usage_callback failed", exc_info=True)
                _set_cached_response(cache_key, response)
                return response
            except Exception:
                raise HTTPException(502, f"Unexpected schema from {target_url}: {str(data)[:400]}")
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            _cooled = _mark_host_dead(target_url)
            duration = time.time() - start
            _tail = f" — host cooled for {DEAD_HOST_COOLDOWN:.0f}s" if _cooled else " — transient, will retry"
            logger.warning(f"LLM async connect to {target_url} failed after {duration:.2f}s: {e}{_tail}")
            if _cooled or attempt >= max_retries:
                raise HTTPException(503, f"Cannot reach {_host_key(target_url)}: {e}")
            if reservation:
                reservation.settle()
            await asyncio.sleep(LLMConfig.RETRY_DELAY * attempt)
        except (httpx.RequestError, httpx.HTTPStatusError) as e:
            duration = time.time() - start
            logger.warning(f"LLM async call attempt {attempt} failed after {duration:.2f}s: {e}")
            if attempt >= max_retries:
                raise HTTPException(502, f"POST {target_url} failed after {max_retries} attempts: {e}")
            if reservation:
                reservation.settle()
            await asyncio.sleep(LLMConfig.RETRY_DELAY * attempt)
        finally:
            if reservation:
                reservation.settle()


def _stream_target_url(url: str) -> str:
    provider = _detect_provider(url)
    if provider == "anthropic":
        return _normalize_anthropic_url(url)
    if provider == "ollama":
        return _normalize_ollama_url(url)
    if provider == "chatgpt-subscription":
        return _normalize_chatgpt_subscription_url(url)
    return _normalize_openai_chat_url(url)


async def stream_llm(url: str, model: str, messages: List[Dict], temperature: float = LLMConfig.DEFAULT_TEMPERATURE,
                     max_tokens: int = LLMConfig.DEFAULT_MAX_TOKENS, headers: Optional[Dict] = None,
                     timeout: int = LLMConfig.STREAM_TIMEOUT, prompt_type: Optional[str] = None,
                     tools: Optional[List[Dict]] = None, session_id: Optional[str] = None,
                     tool_choice_none: bool = False, workload: str = "foreground",
                     disable_thinking: bool = False):
    from src.turn_budget import current_budget

    target_url = _stream_target_url(url)
    async with _local_model_slot(target_url, model, workload):
        budget = current_budget.get()
        reservation = None
        if budget is not None:
            reservation = budget.reserve(messages, tools, max_tokens)
            if reservation is None:
                yield 'event: error\ndata: {"error":"Shared turn token budget exhausted","status":429,"code":"turn_budget"}\n\n'
                return
            # Reserving all available capacity for an uncapped request is
            # internal accounting. Preserve the provider's default limit.
            if max_tokens and max_tokens > 0:
                max_tokens = reservation.output
        try:
            async with aclosing(_stream_llm_inner(
                url, model, messages, temperature=temperature, max_tokens=max_tokens,
                headers=headers, timeout=timeout, prompt_type=prompt_type, tools=tools,
                session_id=session_id, tool_choice_none=tool_choice_none,
                disable_thinking=disable_thinking,
            )) as response:
                async for chunk in response:
                    if reservation is not None:
                        reservation.observe(chunk)
                        if chunk.startswith("data: [DONE]"):
                            reservation.settle()
                    yield chunk
        finally:
            if reservation is not None:
                reservation.settle()


async def _stream_chatgpt_subscription(
    url: str,
    model: str,
    target_url: str,
    headers: Dict,
    payload: Dict,
    stream_timeout: httpx.Timeout,
    degenerate_guard: "_DegenerateStreamGuard",
):
    """Stream the ChatGPT Subscription / Codex Responses protocol."""
    event_name = ""
    input_tokens = 0
    output_tokens = 0
    try:
        client = _get_http_client()
        async with client.stream('POST', target_url, json=payload, headers=headers, timeout=stream_timeout) as r:
            _clear_host_dead(target_url)
            if r.status_code != 200:
                raw = (await r.aread()).decode(errors="replace")
                friendly = _format_chatgpt_subscription_error(r.status_code, raw)
                yield f'event: error\ndata: {json.dumps({"status": r.status_code, "text": friendly, "raw": raw[:500]})}\n\n'
                return
            async for line in r.aiter_lines():
                if not line:
                    continue
                if line.startswith("event:"):
                    event_name = line[6:].strip()
                    continue
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if not raw:
                    continue
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                evt = data.get("type") or event_name
                if evt == "response.output_text.delta":
                    delta = data.get("delta") or ""
                    if delta:
                        _degenerate = degenerate_guard.check(delta)
                        if _degenerate:
                            yield _degenerate
                            return
                        yield f'data: {json.dumps({"delta": delta})}\n\n'
                elif evt == "response.completed":
                    usage = (data.get("response") or {}).get("usage") or data.get("usage") or {}
                    input_tokens = usage.get("input_tokens") or usage.get("prompt_tokens") or input_tokens
                    output_tokens = usage.get("output_tokens") or usage.get("completion_tokens") or output_tokens
                    if input_tokens or output_tokens:
                        yield f'data: {json.dumps({"type": "usage", "data": {"input_tokens": input_tokens, "output_tokens": output_tokens}})}\n\n'
                    yield "data: [DONE]\n\n"
                    return
                elif evt in ("response.failed", "error"):
                    err = data.get("error") or (data.get("response") or {}).get("error") or {}
                    text = err.get("message") if isinstance(err, dict) else str(err or "ChatGPT Subscription request failed")
                    yield f'event: error\ndata: {json.dumps({"status": 502, "text": text})}\n\n'
                    return
            yield "data: [DONE]\n\n"
    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
        _cooled = _mark_host_dead(target_url)
        _tail = f" — host cooled for {DEAD_HOST_COOLDOWN:.0f}s" if _cooled else " — transient, will retry"
        logger.warning(f"ChatGPT Subscription stream connect to {target_url} failed: {e}{_tail}")
        yield f'event: error\ndata: {json.dumps({"error": f"Cannot reach {_host_key(target_url)}", "status": 503})}\n\n'
    except httpx.ReadTimeout:
        yield f'event: error\ndata: {json.dumps({"error": "Read timeout", "status": 504})}\n\n'
    except httpx.NetworkError:
        yield f'event: error\ndata: {json.dumps({"error": "Network error", "status": 502})}\n\n'
    except Exception as e:
        logger.error(f"ChatGPT Subscription stream error: {e}")
        yield f'event: error\ndata: {json.dumps({"error": str(e), "status": 502})}\n\n'


async def _stream_ollama(
    url: str,
    model: str,
    target_url: str,
    headers: Dict,
    payload: Dict,
    stream_timeout: httpx.Timeout,
    degenerate_guard: "_DegenerateStreamGuard",
):
    """Stream the native Ollama /api/chat NDJSON protocol."""
    _ollama_tool_calls: List[Dict] = []
    _harmony_router = _HarmonyStreamRouter()
    try:
        client = _get_http_client()
        async with client.stream('POST', target_url, json=payload, headers=headers, timeout=stream_timeout) as r:
            _clear_host_dead(target_url)
            if r.status_code != 200:
                raw = (await r.aread()).decode(errors="replace")
                friendly = _format_upstream_error(r.status_code, raw, target_url)
                yield f'event: error\ndata: {json.dumps({"status": r.status_code, "text": friendly, "raw": raw[:500]})}\n\n'
                return
            async for line in r.aiter_lines():
                if not line:
                    continue
                try:
                    j = json.loads(line)
                except json.JSONDecodeError:
                    continue
                message = j.get("message") or {}
                thinking = message.get("thinking") or ""
                if thinking:
                    yield _stream_delta_event(thinking, thinking=True)
                content = message.get("content") or ""
                if content:
                    for part, is_thinking in _harmony_router.feed(content):
                        yield _stream_delta_event(part, thinking=is_thinking)
                for tc in message.get("tool_calls") or []:
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        _ollama_tool_calls.append({
                            "id": tc.get("id") or f"call_{len(_ollama_tool_calls)}",
                            "name": fn.get("name") or "",
                            "arguments": json.dumps(fn.get("arguments") or {}),
                        })
                if j.get("done"):
                    for part, is_thinking in _harmony_router.flush():
                        yield _stream_delta_event(part, thinking=is_thinking)
                    if _ollama_tool_calls:
                        yield f'data: {json.dumps({"type": "tool_calls", "calls": _ollama_tool_calls})}\n\n'
                    if j.get("prompt_eval_count") is not None or j.get("eval_count") is not None:
                        yield f'data: {json.dumps({"type": "usage", "data": {"input_tokens": j.get("prompt_eval_count", 0), "output_tokens": j.get("eval_count", 0)}})}\n\n'
                    yield "data: [DONE]\n\n"
                    return
            for part, is_thinking in _harmony_router.flush():
                yield _stream_delta_event(part, thinking=is_thinking)
            yield "data: [DONE]\n\n"
    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
        _cooled = _mark_host_dead(target_url)
        _tail = f" — host cooled for {DEAD_HOST_COOLDOWN:.0f}s" if _cooled else " — transient, will retry"
        logger.warning(f"Ollama stream connect to {target_url} failed: {e}{_tail}")
        yield f'event: error\ndata: {json.dumps({"error": f"Cannot reach {_host_key(target_url)}", "status": 503})}\n\n'
    except httpx.ReadTimeout:
        yield f'event: error\ndata: {json.dumps({"error": "Read timeout", "status": 504})}\n\n'
    except httpx.NetworkError:
        yield f'event: error\ndata: {json.dumps({"error": "Network error", "status": 502})}\n\n'
    except Exception as e:
        logger.error(f"Ollama stream error: {e}")
        yield f'event: error\ndata: {json.dumps({"error": str(e), "status": 502})}\n\n'


async def _stream_anthropic(
    url: str,
    model: str,
    target_url: str,
    headers: Dict,
    payload: Dict,
    stream_timeout: httpx.Timeout,
    degenerate_guard: "_DegenerateStreamGuard",
):
    """Stream the native Anthropic Messages protocol."""
    _anth_input_tokens = 0
    _anth_output_tokens = 0
    # Track tool_use blocks: {index: {id, name, arguments_json}}
    _anth_tool_blocks: Dict[int, Dict] = {}
    _anth_block_idx = -1
    _anth_block_type = ""
    try:
        client = _get_http_client()
        async with client.stream('POST', target_url, json=payload, headers=headers, timeout=stream_timeout) as r:
            _clear_host_dead(target_url)
            if r.status_code != 200:
                raw = (await r.aread()).decode(errors="replace")
                friendly = _format_upstream_error(r.status_code, raw, target_url)
                yield f'event: error\ndata: {json.dumps({"status": r.status_code, "text": friendly, "raw": raw[:500]})}\n\n'
                return
            async for line in r.aiter_lines():
                # SSE allows "data:value" with no space after the colon
                # (the space is optional per the spec). Some gateways and
                # local servers omit it; gating on "data: " dropped their
                # entire stream.
                if not line or not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if not data or not data.startswith("{"):
                    continue
                try:
                    j = json.loads(data)
                    evt = j.get("type", "")
                    if evt == "content_block_start":
                        _anth_block_idx = j.get("index", _anth_block_idx + 1)
                        cb = j.get("content_block") or {}
                        _anth_block_type = cb.get("type", "text")
                        if _anth_block_type == "tool_use":
                            _anth_tool_blocks[_anth_block_idx] = {
                                "id": cb.get("id") or f"call_{_anth_block_idx}",
                                "name": cb.get("name") or "",
                                "arguments": "",
                            }
                    elif evt == "content_block_delta":
                        delta = j.get("delta") or {}
                        delta_type = delta.get("type", "")
                        if delta_type == "text_delta":
                            text = delta.get("text") or ""
                            if text:
                                yield f'data: {json.dumps({"delta": text})}\n\n'
                        elif delta_type == "input_json_delta":
                            # Accumulate tool arguments JSON
                            idx = j.get("index", _anth_block_idx)
                            if idx in _anth_tool_blocks:
                                partial = delta.get("partial_json") or ""
                                _anth_tool_blocks[idx]["arguments"] += partial
                                # Stream tool arg deltas for doc tools
                                if partial and _anth_tool_blocks[idx].get("name") in ("create_document", "update_document", "edit_document"):
                                    yield f'data: {json.dumps({"type": "tool_call_delta", "index": idx, "name": _anth_tool_blocks[idx]["name"], "arg_delta": partial})}\n\n'
                    elif evt == "message_start":
                        _u = j.get("message", {}).get("usage", {})
                        _anth_input_tokens = _u.get("input_tokens", 0)
                        # Surface prompt-cache effectiveness: cache_read > 0 means the
                        # stable system+tools prefix was served from cache this round.
                        _c_read = _u.get("cache_read_input_tokens", 0)
                        _c_write = _u.get("cache_creation_input_tokens", 0)
                        if _c_read or _c_write:
                            logger.info(
                                "[anthropic-cache] read=%s write=%s fresh_input=%s",
                                _c_read, _c_write, _anth_input_tokens,
                            )
                    elif evt == "message_delta":
                        _anth_output_tokens = j.get("usage", {}).get("output_tokens", 0)
                    elif evt == "message_stop":
                        # Emit accumulated tool calls in OpenAI-compatible format
                        if _anth_tool_blocks:
                            calls = []
                            for idx in sorted(_anth_tool_blocks):
                                tb = _anth_tool_blocks[idx]
                                calls.append({
                                    "id": tb["id"],
                                    "name": tb["name"],
                                    "arguments": tb["arguments"],
                                })
                            yield f'data: {json.dumps({"type": "tool_calls", "calls": calls})}\n\n'
                        if _anth_input_tokens or _anth_output_tokens:
                            yield f'data: {json.dumps({"type": "usage", "data": {"input_tokens": _anth_input_tokens, "output_tokens": _anth_output_tokens}})}\n\n'
                        yield "data: [DONE]\n\n"
                        return
                    elif evt == "error":
                        err_msg = j.get("error", {}).get("message", "Unknown error")
                        yield f'event: error\ndata: {json.dumps({"error": err_msg, "status": 400})}\n\n'
                        return
                except json.JSONDecodeError:
                    continue
            yield "data: [DONE]\n\n"
    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
        _cooled = _mark_host_dead(target_url)
        _tail = f" — host cooled for {DEAD_HOST_COOLDOWN:.0f}s" if _cooled else " — transient, will retry"
        logger.warning(f"Anthropic stream connect to {target_url} failed: {e}{_tail}")
        yield f'event: error\ndata: {json.dumps({"error": f"Cannot reach {_host_key(target_url)}", "status": 503})}\n\n'
    except httpx.ReadTimeout:
        yield f'event: error\ndata: {json.dumps({"error": "Read timeout", "status": 504})}\n\n'
    except httpx.NetworkError:
        yield f'event: error\ndata: {json.dumps({"error": "Network error", "status": 502})}\n\n'
    except Exception as e:
        logger.error(f"Anthropic stream error: {e}")
        yield f'event: error\ndata: {json.dumps({"error": str(e), "status": 502})}\n\n'


async def _stream_openai_compatible(
    url: str,
    model: str,
    target_url: str,
    headers: Dict,
    payload: Dict,
    stream_timeout: httpx.Timeout,
    degenerate_guard: "_DegenerateStreamGuard",
):
    """Stream the OpenAI-compatible SSE protocol (the default provider path)."""
    # Accumulate native tool_calls across streaming chunks
    _tc_acc: Dict[int, Dict] = {}  # index -> {id, name, arguments}
    # Usage is cumulative within a request. Publish only the latest snapshot.
    _usage_data = None
    _finish_reason = None
    _tc_last_idx = [-1]  # most-recently-touched slot, for providers that omit `index`
    # For thinking models: prepend <think> to first content delta so frontend
    # can detect thinking-in-progress (some models output </think> but no <think>)
    _thinking_model = _supports_thinking(model)
    _first_content_sent = False
    _in_think_tag = False        # True while consuming <think>…</think> content
    _think_open_stripped = False  # opening <think> tag already removed
    _harmony_router = _HarmonyStreamRouter()
    _harmony_active = False       # sticky: gpt-oss harmony <|channel|> stream detected
    _actual_model = ""
    _actual_model_announced = False

    def _emit_tool_calls():
        """Build the tool_calls event string if any were accumulated."""
        if not _tc_acc:
            return None
        calls = [_tc_acc[i] for i in sorted(_tc_acc)]
        return f'data: {json.dumps({"type": "tool_calls", "calls": calls})}\n\n'

    def _format_routed_content(parts: List[Tuple[str, bool]]) -> List[str]:
        nonlocal _first_content_sent
        events = []
        for part, is_thinking in parts:
            if is_thinking:
                events.append(_stream_delta_event(part, thinking=True))
                continue
            # Some thinking backends start normal content with a stray closing
            # tag. Repair only that shape; do not wrap every first token for
            # model families like MiniMax, which often stream ordinary answers.
            if _thinking_model and not _first_content_sent and part.lstrip().lower().startswith("</think"):
                part = "<think>" + part
            _first_content_sent = True
            events.append(_stream_delta_event(part))
        return events

    try:
        client = _get_http_client()
        headers = await apply_kimi_code_headers_async(client, headers, target_url)
        async with client.stream('POST', target_url, json=payload, headers=headers, timeout=stream_timeout) as r:
            _clear_host_dead(target_url)
            if r.status_code != 200:
                raw = (await r.aread()).decode(errors="replace")
                friendly = _format_upstream_error(r.status_code, raw, target_url)
                yield f'event: error\ndata: {json.dumps({"status": r.status_code, "text": friendly, "raw": raw[:500]})}\n\n'
                return

            async for line in r.aiter_lines():
                if not line:
                    continue

                # SSE allows "data:value" with no space after the colon; gating
                # on "data: " silently dropped content + usage from providers
                # that omit it.
                if line.startswith("data:"):
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break

                    try:
                        if data.strip():
                            if data.startswith("{"):
                                j = json.loads(data)
                                if j.get("error"):
                                    raise ValueError("Provider reported an in-stream error")
                                chunk_model = j.get("model")
                                if isinstance(chunk_model, str) and chunk_model.strip():
                                    _actual_model = chunk_model.strip()
                                    if (
                                        not _actual_model_announced
                                        and not _same_model_identity(_actual_model, model)
                                    ):
                                        _actual_model_announced = True
                                        yield f'data: {json.dumps({"type": "model_actual", "requested_model": model, "model": _actual_model})}\n\n'
                                # Usage chunk (from stream_options)
                                _choices = j.get("choices") or []
                                if _choices and isinstance(_choices[0], dict):
                                    _finish_reason = _choices[0].get("finish_reason") or _finish_reason
                                    if _finish_reason in ("length", "content_filter"):
                                        yield f'event: error\ndata: {json.dumps({"error": "Model generation stopped: " + _finish_reason, "status": 502})}\n\n'
                                        return
                                # Some gateways attach usage to the last content or tool delta.
                                u = j.get("usage")
                                if isinstance(u, dict) and any(k in u for k in ("prompt_tokens", "completion_tokens")):
                                    _usage_data = {"input_tokens": u.get("prompt_tokens", 0), "output_tokens": u.get("completion_tokens", 0)}
                                    # llama.cpp puts a `timings` block alongside `usage` with the
                                    # TRUE generation speed (predicted_per_second) — pure decode,
                                    # excluding prefill/network. Pass it through so the UI shows the
                                    # real gen t/s instead of recomputing tokens/wall-clock (which
                                    # includes prefill and reads ~20-40% low). Prefill speed too.
                                    _tm = j.get("timings")
                                    if isinstance(_tm, dict):
                                        if _tm.get("predicted_per_second"):
                                            _usage_data["gen_tps"] = round(_tm["predicted_per_second"], 2)
                                        if _tm.get("prompt_per_second"):
                                            _usage_data["prefill_tps"] = round(_tm["prompt_per_second"], 2)
                                    if _actual_model:
                                        _usage_data["model"] = _actual_model
                                        if not _same_model_identity(_actual_model, model):
                                            _usage_data["requested_model"] = model
                                if "choices" in j:
                                    _c0 = (j["choices"] or [None])[0]
                                    if _c0 is None:
                                        continue
                                    delta = _c0.get("delta") or {}
                                    if isinstance(delta, dict):
                                        # Text content
                                        # Reasoning tokens (VLLM --reasoning-parser, e.g. Qwen3/DeepSeek-R1, Nemotron). vLLM 0.20.2 / NIM emit the field as `reasoning`; older builds use `reasoning_content`. Some OpenAI-compatible Ollama builds use `thinking`.
                                        reasoning = delta.get("reasoning_content") or delta.get("reasoning") or delta.get("thinking") or ""
                                        content = delta.get("content") or ""
                                        # Mistral structured content: content is a list of typed blocks
                                        # ({"type": "thinking", ...}, {"type": "text", ...}). Split into
                                        # reasoning + text so thinking streams into the thinking panel.
                                        if isinstance(content, list):
                                            text_part, thinking_part = _normalize_mistral_content(content)
                                            if thinking_part:
                                                reasoning = (reasoning + thinking_part) if reasoning else thinking_part
                                            content = text_part
                                        if reasoning:
                                            _degenerate = degenerate_guard.check(reasoning)
                                            if _degenerate:
                                                yield _degenerate
                                                return
                                            yield _stream_delta_event(reasoning, thinking=True)
                                        if content:
                                            content = _strip_visible_chat_template_artifacts(content)
                                            if not content:
                                                continue
                                            _degenerate = degenerate_guard.check(content)
                                            if _degenerate:
                                                yield _degenerate
                                                return
                                            content = re.sub(r"<mm:think(\s+[^>]*)?>", r"<think\1>", content, flags=re.IGNORECASE)
                                            content = re.sub(r"</mm:think>", "</think>", content, flags=re.IGNORECASE)
                                            stripped = content.lstrip()
                                            # gpt-oss harmony format (<|channel|>analysis/final): route via the harmony
                                            # stream router. Sticky once the first marker appears — distinct from the
                                            # <think> path below (handled in the else, preserving #2588 behaviour).
                                            if _harmony_active or "<|" in content:
                                                _harmony_active = True
                                                for event in _format_routed_content(_harmony_router.feed(content)):
                                                    yield event
                                            else:
                                                # Auto-detect <think>…</think> in content stream.
                                                # Covers Qwen3-derived models (Qwopus, QwQ forks) whose
                                                # names don't match _THINKING_MODEL_PATTERNS but still
                                                # emit literal <think> markup via llama.cpp --jinja.
                                                if not _first_content_sent and not _thinking_model and not _in_think_tag and stripped.lower().startswith("<think"):
                                                    _thinking_model = True
                                                    _in_think_tag = True
                                                if _in_think_tag:
                                                    close_idx = content.lower().find("</think>")
                                                    if close_idx != -1:
                                                        # Split: up-to-</think> → thinking, remainder → content
                                                        think_part = content[:close_idx]
                                                        if not _think_open_stripped:
                                                            # Strip the opening <think[...] > from the first chunk.
                                                            # Use a dedicated flag — _first_content_sent stays False
                                                            # throughout the think block, so it must not be reused.
                                                            tag_end = think_part.lower().find(">")
                                                            if tag_end != -1:
                                                                think_part = think_part[tag_end + 1:]
                                                            _think_open_stripped = True
                                                        regular_part = content[close_idx + len("</think>"):]
                                                        _in_think_tag = False
                                                        if think_part:
                                                            yield f'data: {json.dumps({"delta": think_part, "thinking": True})}\n\n'
                                                        if regular_part:
                                                            _first_content_sent = True
                                                            yield f'data: {json.dumps({"delta": regular_part})}\n\n'
                                                    else:
                                                        # Still inside <think>: route to thinking channel
                                                        if not _think_open_stripped:
                                                            # Strip the opening <think[...] > tag (first chunk only)
                                                            tag_end = stripped.lower().find(">")
                                                            if tag_end != -1:
                                                                content = stripped[tag_end + 1:]
                                                            _think_open_stripped = True
                                                        if content:
                                                            yield f'data: {json.dumps({"delta": content, "thinking": True})}\n\n'
                                                else:
                                                    # Some thinking backends start normal content with a
                                                    # stray closing tag. Repair only that shape; do not
                                                    # wrap every first token for model families like
                                                    # MiniMax, which often stream ordinary answers.
                                                    if _thinking_model and not _first_content_sent and stripped.lower().startswith("</think"):
                                                        content = "<think>" + content
                                                    _first_content_sent = True
                                                    yield f'data: {json.dumps({"delta": content})}\n\n'
                                        # Native tool calls — accumulate across chunks
                                        for tc in delta.get("tool_calls") or []:
                                            if tc is None:
                                                continue
                                            func = tc.get("function") or {}
                                            raw_idx = tc.get("index")
                                            if raw_idx is None:
                                                # Gemini's OpenAI-compat layer omits `index` on
                                                # parallel tool calls (every delta arrives as
                                                # index=None) and sends each call complete in one
                                                # delta. Without this, all parallel calls collide
                                                # into slot 0 — later calls overwrite the first's
                                                # name and CORRUPT its arguments by concatenation,
                                                # so only one malformed call survives and the
                                                # follow-up round 400s. A function name marks the
                                                # start of a new call → allocate a fresh slot;
                                                # an arg-only continuation attaches to the last.
                                                if func.get("name") or _tc_last_idx[0] < 0:
                                                    # Next free slot ABOVE any existing key (not
                                                    # len()), so a provider mixing integer indices
                                                    # with index=None can never collide.
                                                    idx = max(_tc_acc, default=-1) + 1
                                                else:
                                                    idx = _tc_last_idx[0]
                                            else:
                                                idx = raw_idx
                                            _tc_last_idx[0] = idx
                                            if idx not in _tc_acc:
                                                _tc_acc[idx] = {"id": "", "name": "", "arguments": ""}
                                            if tc.get("id"):
                                                _tc_acc[idx]["id"] = tc["id"]
                                            # Gemini 3 returns an opaque thought_signature in
                                            # extra_content on the function-call delta. It MUST be
                                            # echoed back on the assistant tool_call next round or the
                                            # follow-up request 400s ("Function call is missing a
                                            # thought_signature"). Preserve it verbatim; other
                                            # providers never send it, so this is a no-op for them.
                                            if tc.get("extra_content"):
                                                _tc_acc[idx]["extra_content"] = tc["extra_content"]
                                            if func.get("name"):
                                                _tc_acc[idx]["name"] = func["name"]
                                            if "arguments" in func:
                                                # Guard against a null arguments delta: `func` can be
                                                # {"arguments": None} (JSON null), and a raw `+= None`
                                                # raises TypeError that the broad except swallows,
                                                # silently dropping the rest of the chunk. Matches the
                                                # Anthropic accumulator (`partial = ... or ""`) above.
                                                _tc_acc[idx]["arguments"] += func["arguments"] or ""
                                                # Stream tool arg deltas for doc tools
                                                if func["arguments"] and _tc_acc[idx].get("name") in ("create_document", "update_document", "edit_document"):
                                                    yield f'data: {json.dumps({"type": "tool_call_delta", "index": idx, "name": _tc_acc[idx]["name"], "arg_delta": func["arguments"]})}\n\n'
                                elif "text" in j:
                                    if j["text"]:
                                        for event in _format_routed_content(_harmony_router.feed(j["text"])):
                                            yield event
                            elif _tc_acc:
                                raise ValueError("Unexpected non-JSON data in tool stream")
                            else:
                                if data.strip():
                                    for event in _format_routed_content(_harmony_router.feed(data)):
                                        yield event
                    except Exception as e:
                        # Never publish a partial action batch on a later DONE.
                        logger.warning("Invalid stream chunk (%s)", type(e).__name__)
                        yield 'event: error\ndata: {"error": "Invalid model stream chunk", "status": 502}\n\n'
                        return

            else:
                # EOF alone cannot authorize a batch. Some providers omit DONE
                # but supply an explicit finish reason.
                if not _finish_reason:
                    yield f'event: error\ndata: {json.dumps({"error": "Model stream ended before completion", "status": 502})}\n\n'
                    return
            if _usage_data is not None:
                yield f'data: {json.dumps({"type": "usage", "data": _usage_data})}\n\n'
            for event in _format_routed_content(_harmony_router.flush()):
                yield event
            tc_event = _emit_tool_calls()
            if tc_event:
                yield tc_event
            yield "data: [DONE]\n\n"

    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
        _cooled = _mark_host_dead(target_url)
        _tail = f" — host cooled for {DEAD_HOST_COOLDOWN:.0f}s" if _cooled else " — transient, will retry"
        logger.warning(f"Stream connect to {target_url} failed: {e}{_tail}")
        yield f'event: error\ndata: {json.dumps({"error": f"Cannot reach {_host_key(target_url)}", "status": 503})}\n\n'
    except httpx.ReadTimeout:
        yield f'event: error\ndata: {json.dumps({"error": "Read timeout", "status": 504})}\n\n'
    except httpx.NetworkError:
        yield f'event: error\ndata: {json.dumps({"error": "Network error", "status": 502})}\n\n'
    except Exception as e:
        logger.error(f"Stream error: {e}")
        yield f'event: error\ndata: {json.dumps({"error": str(e), "status": 502})}\n\n'


_STREAM_HANDLERS = {
    "chatgpt-subscription": _stream_chatgpt_subscription,
    "ollama": _stream_ollama,
    "anthropic": _stream_anthropic,
}


async def _stream_llm_inner(url: str, model: str, messages: List[Dict], temperature: float = LLMConfig.DEFAULT_TEMPERATURE,
                            max_tokens: int = LLMConfig.DEFAULT_MAX_TOKENS, headers: Optional[Dict] = None,
                            timeout: int = LLMConfig.STREAM_TIMEOUT, prompt_type: Optional[str] = None,
                            tools: Optional[List[Dict]] = None, session_id: Optional[str] = None,
                            tool_choice_none: bool = False, disable_thinking: bool = False):
    """Stream LLM responses with improved error handling.

    Yields SSE chunks:
      - data: {"delta": "text"}           — text content
      - data: {"type": "tool_calls", ...}  — accumulated native tool calls (before DONE)
      - event: error                       — errors
      - data: [DONE]                       — end of stream
    """
    messages_copy = _prepare_messages(messages)
    provider, target_url, h, payload = _build_stream_request(
        url, model, messages_copy, temperature, max_tokens, headers,
        tools, session_id, tool_choice_none, disable_thinking=disable_thinking,
    )

    # Connect budget from LLMConfig.CONNECT_TIMEOUT (env LLM_CONNECT_TIMEOUT).
    # The dead-host cooldown still bounds a genuinely unreachable upstream, so a
    # wider connect budget only affects first contact and stops a brief cold
    # connect blip (offshore/public endpoints) surfacing as a 503 on this stream
    # path, which -- unlike llm_call -- does not retry the connect.
    stream_timeout = _stream_timeout(timeout)

    if _is_host_dead(target_url):
        yield f'event: error\ndata: {json.dumps({"error": f"Upstream {_host_key(target_url)} unreachable (cooldown active)", "status": 503})}\n\n'
        return
    note_model_activity(target_url, model)
    degenerate_guard = _DegenerateStreamGuard(model)

    handler = _STREAM_HANDLERS.get(provider, _stream_openai_compatible)
    async for chunk in handler(
        url,
        model,
        target_url,
        h,
        payload,
        stream_timeout,
        degenerate_guard,
    ):
        yield chunk


def _summarize_stream_error(err_chunk: Optional[str]) -> str:
    """Pull a short human reason out of an `event: error` SSE chunk for the
    fallback notice. Returns a generic message if it can't be parsed."""
    if not err_chunk:
        return "primary model failed"
    try:
        for line in err_chunk.split("\n"):
            if line.startswith("data: "):
                j = json.loads(line[6:])
                txt = j.get("text") or j.get("error") or ""
                status = j.get("status")
                msg = (f"HTTP {status}: " if status else "") + str(txt)
                return msg[:200].strip() or "primary model failed"
    except Exception:
        pass
    return "primary model failed"


def _stream_error_status(err_chunk: Optional[str]) -> Optional[int]:
    """Return the HTTP-like status embedded in an `event: error` chunk."""
    if not err_chunk:
        return None
    try:
        for line in err_chunk.splitlines():
            if not line.startswith("data:"):
                continue
            payload = json.loads(line[5:].strip())
            if not isinstance(payload, dict):
                continue
            status = payload.get("status")
            if status is None and isinstance(payload.get("error"), dict):
                status = payload["error"].get("status")
            if status is not None:
                return int(status)
    except Exception:
        pass
    return None


_STREAM_RETRY_ATTEMPTS = 3


def _is_retryable_stream_error(status: Optional[int]) -> bool:
    """Transient upstream failures worth retrying on the same candidate."""
    return status in (408, 429) or (status is not None and 500 <= status < 600)


async def stream_llm_with_fallback(candidates, messages, **kwargs):
    """Wrap stream_llm with bounded retries and an ordered fallback chain.

    `candidates` is a list of (url, model, headers). Each is tried in order,
    but only retried on a *pre-content* failure — i.e. an ``event: error``
    that arrives before any assistant text / tool-call data has been yielded.
    A pre-content transient error (429, 408, 5xx — including timeouts and
    connection failures, which surface as 502/503/504) is retried on the same
    candidate with backoff (10s, then 20s); other pre-content errors move to
    the next candidate. Once a candidate has emitted real output we never
    switch or retry (that would duplicate streamed tokens); a later error
    from that candidate passes through unchanged. The dead-host cooldown in
    stream_llm makes repeat attempts at an offline primary effectively instant.

    Yields the same SSE chunk protocol as stream_llm.
    """
    cands = _dedupe_candidates(candidates)
    if not cands:
        yield f'event: error\ndata: {json.dumps({"error": "No model endpoint configured", "status": 503})}\n\n'
        return

    primary_model = cands[0][1]
    last_error = None
    for i, (url, model, headers) in enumerate(cands):
        is_last = (i == len(cands) - 1)
        for attempt in range(1, _STREAM_RETRY_ATTEMPTS + 1):
            emitted = False
            moved_on = False
            retry_chunk = None
            # A pre-content break must release the model slot and token reservation
            # before the next attempt/candidate attempts admission.
            async with aclosing(stream_llm(url, model, messages, headers=headers, **kwargs)) as stream:
                async for chunk in stream:
                    if chunk.startswith("event: error"):
                        if '"code":"turn_budget"' in chunk:
                            yield chunk
                            return
                        status = _stream_error_status(chunk)
                        if not emitted and _is_retryable_stream_error(status) and attempt < _STREAM_RETRY_ATTEMPTS:
                            retry_chunk = chunk
                            logger.warning(
                                "[stream] %s transient error (status %s) before output; retry %s/%s",
                                model, status, attempt, _STREAM_RETRY_ATTEMPTS - 1,
                            )
                            break
                        if not emitted and not is_last:
                            # Pre-content failure with fallbacks left — swallow and
                            # move to the next candidate.
                            last_error = chunk
                            moved_on = True
                            if i == 0:
                                logger.warning(f"[fallback] primary {model} failed before output; trying fallback")
                            else:
                                logger.warning(f"[fallback] candidate {model} failed; trying next")
                            break
                        yield chunk
                        continue
                    # Any data chunk other than the terminal [DONE] means real output.
                    if chunk.startswith("data: ") and not chunk.startswith("data: [DONE]"):
                        try:
                            event_data = json.loads(chunk[6:])
                        except Exception:
                            event_data = {}
                        # Metadata does not commit a candidate. A gateway can send
                        # usage/model information before failing without any output.
                        # Keep fallback available until text or tool data is emitted.
                        if not (event_data.get("delta")
                                or event_data.get("type") in ("tool_calls", "tool_call_delta")):
                            yield chunk
                            continue
                        # First real output from a NON-primary candidate: tell the client
                        # the selected model failed and another answered. Without this the
                        # fallback is invisible — a misconfigured provider looks like it
                        # works because the reply is shown under the originally selected
                        # model's name (e.g. a Bedrock/Claude endpoint that 400s every
                        # request but appears fine because another model silently answered).
                        if not emitted and i > 0:
                            yield ('data: ' + json.dumps({
                                "type": "fallback",
                                "selected_model": primary_model,
                                "answered_by": model,
                                "reason": _summarize_stream_error(last_error),
                            }) + '\n\n')
                        emitted = True
                    yield chunk
            if retry_chunk is not None:
                await asyncio.sleep(LLMConfig.RETRY_DELAY * attempt)
                continue
            if moved_on:
                break
            return  # candidate finished (success, or terminal error already sent)
        if moved_on:
            continue
    # Every candidate failed pre-content — surface the last error.
    if last_error:
        yield last_error
