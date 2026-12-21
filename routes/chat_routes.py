"""Chat routes — /api/chat, /api/chat_stream, /api/inject_context, /api/search."""

import asyncio
import json
import os
import re
import time
import logging
from typing import Dict, Any, AsyncGenerator, List

from fastapi import APIRouter, Request, HTTPException, Form, Query
from fastapi.responses import StreamingResponse
from pydantic import ValidationError

from core.models import ChatMessage
from src.request_models import ChatRequest
from src.llm_core import llm_call_async, stream_llm, stream_llm_with_fallback, normalize_model_id
from src.agent_loop import stream_agent_loop
from src import agent_runs
from src.agent.checkpoints import RunCheckpoint, recovery_context
from src.model_context import estimate_tokens
from src.chat_helpers import coerce_message_and_session
from src.endpoint_resolver import normalize_base as _normalize_base, build_chat_url
from src.session_search import search_session_messages
from src.prompt_security import untrusted_context_message
from core.exceptions import SessionNotFoundError
from src.auth_helpers import effective_user, get_current_user
from routes.session_routes import _verify_session_owner
from routes.document_helpers import _owner_session_filter
from core.database import SessionLocal, get_session_mode, set_session_mode
from core.database import Session as DBSession, ChatMessage as DBChatMessage
from core.database import utcnow_naive as _utcnow_naive
from core.database import Document as DBDocument, ModelEndpoint
from core.log_safety import redact_url
from routes.research_routes import _resolve_research_endpoint
from routes.model_routes import _visible_models
from routes.chat_helpers import (
    resolve_session_auth,
    build_chat_context,
    save_assistant_response,
    run_post_response_tasks,
    clean_thinking_for_save,
    _enforce_chat_privileges,
    _normalize_model_id_from_cache,
    _allowed_models_for_request,
)
from src.action_intents import (
    ToolIntent, classify_tool_intent as _classify_tool_intent, is_local_lookup,
    is_site_search, can_presearch_message, requests_no_web, requests_site_navigation,
)
from src.tool_security import apply_plan_restrictions
from src.tool_policy import (
    WEB_TOOL_NAMES,
    build_effective_tool_policy,
    is_web_search_explicitly_denied,
    tool_toggle_enabled,
    web_search_enabled_for_turn,
)

logger = logging.getLogger(__name__)

# Track active streams for partial-save safety net
_active_streams: Dict[str, dict] = {}
_IMAGE_MODEL_PREFIXES = ("gpt-image", "dall-e", "chatgpt-image")


def _stream_set(session_id: str, **fields) -> None:
    """Update fields on the active-stream entry for `session_id`, or
    no-op if the entry has already been popped. Using .get() avoids a
    KeyError race between `if x in d` and `d[x]["k"] = v` if a sibling
    finally pops the key in between (which becomes possible the moment
    a coroutine cancellation reaches an inner cleanup before the
    outermost cleanup runs)."""
    rec = _active_streams.get(session_id)
    if rec is None:
        return
    rec.update(fields)


def _run_is_active(session_id: str) -> bool:
    """Single registry view: a detached agent_runs drain OR a live
    _active_streams entry both mean "this session has a run in flight".

    stop/resume/status all go through here (plus agent_runs.stop for
    cancellation) instead of each handler combining the two registries
    ad hoc."""
    if agent_runs.is_active(session_id):
        return True
    return session_id in _active_streams


def _run_status_view(session_id: str) -> dict | None:
    """Unified status for stop/resume/status: None when no run exists."""
    rec = _active_streams.get(session_id)
    if rec is not None:
        return dict(rec)
    if agent_runs.is_active(session_id):
        return {"status": "streaming", "detached": True}
    return None


def _run_stop(session_id: str) -> bool:
    """Cancel a run through the single registry. Returns True if a
    drain task was cancelled."""
    stopped = agent_runs.stop(session_id)
    # A Stop must also stop detached subagents. They are separate asyncio
    # tasks, so cancelling the parent drain alone would leave them running.
    try:
        from src import subagents
        manager = subagents.get_manager(session_id)
        if manager is not None:
            manager.cancel_all()
    except Exception:
        logger.debug("subagent cancel_all failed for %s", session_id, exc_info=True)
    # Belt-and-suspenders: a cancelled drain's generator finally pops its
    # own entry, but drop it here too so status flips immediately instead
    # of waiting on the cancellation round-trip.
    _active_streams.pop(session_id, None)
    return stopped


def _save_partial_response(sess, session_manager, full_response: str, *,
                           model: str | None, requested_model: str | None,
                           incognito: bool = False) -> None:
    """Single save-partial helper for client-disconnect paths (chat mode
    and agent mode previously duplicated this block and could drift).

    Strips reasoning scratchpad via clean_thinking_for_save so the saved
    bubble holds only the real reply. Never masks the caller's
    CancelledError: failures are logged, not raised.
    """
    if not full_response:
        return
    try:
        content, md = clean_thinking_for_save(
            full_response,
            {"stopped": True, "model": model, "requested_model": requested_model},
        )
        sess.add_message(ChatMessage("assistant", content, metadata=md))
        if not incognito:
            session_manager.save_sessions()
    except Exception:
        logger.exception("Failed to save partial response on disconnect")


def _message_plain_text(content: Any) -> str:
    if isinstance(content, list):
        parts: List[str] = []
        for block in content:
            if isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
            elif isinstance(block, str):
                parts.append(block)
        return " ".join(parts)
    return str(content or "")


def _last_user_plain_text(messages: List[Dict[str, Any]]) -> str:
    for msg in reversed(messages or []):
        if msg.get("role") == "user":
            return _message_plain_text(msg.get("content"))
    return ""


def _ensure_current_request_is_latest_user(messages: List[Dict[str, Any]], current_message: str) -> List[Dict[str, Any]]:
    """Defensively keep detached streams grounded on the request that created them."""
    current = str(current_message or "").strip()
    if not current:
        return messages
    latest = _last_user_plain_text(messages).strip()
    if latest == current or current in latest or latest in current:
        return messages
    logger.warning(
        "[chat_stream] latest user context mismatch; appending current request for model call. latest=%r current=%r",
        latest[:120],
        current[:120],
    )
    repaired = list(messages or [])
    repaired.append({"role": "user", "content": current})
    return repaired


_WEB_FOLLOWUP_RE = re.compile(
    r"^\s*(?:(?:can|could|would|will)\s+you\s+)?"
    r"(?:check|try\s+again|look(?:\s+now|\s+it\s+up)?|search(?:\s+now|\s+online|\s+it)?|"
    r"do\s+it|again)\??\s*$",
    re.I,
)
_RECENT_WEB_CONTEXT_RE = re.compile(
    r"\b(?:weather|forecast|rain|raining|hourly|news|headlines|rate|exchange|currency|"
    r"price|current|latest|search|look\s+up|online)\b",
    re.I,
)


def _recent_session_text(sess, limit: int = 8, max_chars: int = 2000) -> str:
    history = getattr(sess, "history", None) or getattr(sess, "_history", None) or []
    chunks: List[str] = []
    for msg in history[-limit:]:
        content = getattr(msg, "content", None)
        if content is None and isinstance(msg, dict):
            content = msg.get("content")
        text = _message_plain_text(content).strip()
        if text:
            chunks.append(text)
    return " ".join(chunks)[-max_chars:]


def _is_contextual_web_followup(message: str, sess) -> bool:
    """Treat short retry/check replies as web lookups when recent context was web."""
    if not message or not _WEB_FOLLOWUP_RE.search(message):
        return False
    return bool(_RECENT_WEB_CONTEXT_RE.search(_recent_session_text(sess)))


def _remember_workspace(sess, session_id: str, workspace: str) -> None:
    """Keep the live session and sidebar grouping aligned with a vetted selection."""
    if getattr(sess, "workspace", None) == workspace:
        return
    sess.workspace = workspace
    try:
        with SessionLocal() as db:
            db.query(DBSession).filter(DBSession.id == session_id).update(
                {DBSession.workspace: workspace}
            )
            db.commit()
    except Exception:
        logger.debug("workspace persist failed for %s", session_id, exc_info=True)


def _resolve_request_workspace(request, raw_value) -> tuple:
    """Resolve the posted workspace for this request: (workspace, rejected).

    Privilege is checked BEFORE the path ever touches the filesystem. Only
    admin/single-user callers can use the workspace-backed file/shell tools,
    so only they get vet_workspace() and the workspace_rejected signal. For
    any other caller the submitted value is dropped uniformly, with no vetting
    and no event: otherwise the presence/absence of workspace_rejected would
    let a non-admin chat caller probe which host paths exist.

    vet_workspace rejects non-directories, sensitive roots (.ssh, .gnupg,
    ...), filesystem roots, and directories that reject writes. A rejected
    selection must stop the run before unconfined tools become available.
    """
    requested = (raw_value or "").strip()
    if not requested:
        return "", ""
    from src.tool_security import owner_is_admin_or_single_user
    if not owner_is_admin_or_single_user(get_current_user(request)):
        return "", ""
    from src.tool_execution import BoundWorkspace, vet_workspace
    workspace = vet_workspace(requested)
    if not workspace:
        return "", requested
    try:
        from services.workspace_git import managed_head
        bound = BoundWorkspace(workspace, managed_head(workspace, get_current_user(request)))
    except OSError:
        return "", requested
    return bound, ""


def _session_url_matches_endpoint(session_url: str, endpoint_base: str) -> bool:
    if not session_url or not endpoint_base:
        return False
    sess = session_url.rstrip("/")
    base = _normalize_base(endpoint_base).rstrip("/")
    variants = {
        base,
        base + "/chat/completions",
        build_chat_url(base).rstrip("/"),
    }
    return sess in variants or sess.startswith(base + "/")


def _clear_orphaned_session_endpoint(sess, owner: str | None = None) -> bool:
    """Clear a session model if its endpoint was deleted from ModelEndpoint."""
    if not getattr(sess, "endpoint_url", ""):
        return False
    db = SessionLocal()
    try:
        q = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True)
        if owner:
            from src.auth_helpers import owner_filter
            q = owner_filter(q, ModelEndpoint, owner)
        endpoints = q.all()
        for ep in endpoints:
            if _session_url_matches_endpoint(sess.endpoint_url or "", ep.base_url or ""):
                return False
        db_session = db.query(DBSession).filter(DBSession.id == sess.id).first()
        if db_session:
            db_session.endpoint_url = ""
            db_session.model = ""
            db_session.updated_at = _utcnow_naive()
            db.commit()
        sess.endpoint_url = ""
        sess.model = ""
        sess.headers = {}
        return True
    except Exception as e:
        logger.warning("Failed to clear orphaned session endpoint", exc_info=e)
        db.rollback()
        return False
    finally:
        db.close()


def _endpoint_cache_contains_model(endpoint, model: str) -> bool:
    """Return True when a populated endpoint model cache includes ``model``.

    Empty/malformed caches are treated as unknown rather than a negative match
    so older image endpoints without cached models still work.
    """
    raw = getattr(endpoint, "cached_models", None)
    if not raw:
        return True
    try:
        models = json.loads(raw) if isinstance(raw, str) else raw
    except Exception as e:
        logger.warning("Failed to parse cached models list, treating as containing model", exc_info=e)
        return True
    if not isinstance(models, list) or not models:
        return True
    wanted = (model or "").strip()
    return wanted in {str(item).strip() for item in models}


def _is_image_generation_session(sess, owner: str | None = None) -> bool:
    """Whether this chat session should bypass text chat and generate images.

    Model-name prefixes are explicit image models. Endpoint type is only used
    when the current session endpoint actually matches that image endpoint, and
    when a populated endpoint model cache includes the selected model. This
    prevents an image endpoint on the same host from misrouting ordinary text
    models into the image-generation path.
    """
    model = (getattr(sess, "model", "") or "").strip()
    if any(model.lower().startswith(prefix) for prefix in _IMAGE_MODEL_PREFIXES):
        return True

    endpoint_url = (getattr(sess, "endpoint_url", "") or "").strip()
    if not endpoint_url:
        return False

    db = SessionLocal()
    try:
        q = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True)
        if owner:
            from src.auth_helpers import owner_filter
            q = owner_filter(q, ModelEndpoint, owner)
        endpoints = q.all()
        for endpoint in endpoints:
            if (getattr(endpoint, "model_type", None) or "llm") != "image":
                continue
            if not _session_url_matches_endpoint(endpoint_url, getattr(endpoint, "base_url", "") or ""):
                continue
            if _endpoint_cache_contains_model(endpoint, model):
                return True
    except Exception as e:
        logger.warning("Image-session endpoint check failed", exc_info=e)
        return False
    finally:
        db.close()
    return False


def _recover_empty_session_model(sess, session_id: str, owner: str | None = None) -> bool:
    """Re-populate sess.model from the matching endpoint's cached models.

    Covers the window between endpoint setup and the first chat send: the
    picker showed a model in the dropdown but the session record never got
    written (Issue #587 — UI uses the cached endpoint list, not s.model).
    For ChatGPT Subscription, also repairs stale OpenAI API model names such as
    ``gpt-5`` that are not accepted by the Codex-backed ChatGPT account route.
    """
    current_model = (getattr(sess, "model", "") or "").strip()
    endpoint_url = (getattr(sess, "endpoint_url", "") or "").strip()
    is_chatgpt_subscription = False
    if current_model:
        try:
            from src.chatgpt_subscription import is_chatgpt_subscription_base
            is_chatgpt_subscription = is_chatgpt_subscription_base(endpoint_url)
            if not is_chatgpt_subscription:
                return False
        except Exception as e:
            logger.warning("ChatGPT-subscription base check failed", exc_info=e)
            return False
    db = SessionLocal()
    try:
        # Prefer the endpoint whose base URL matches the session — we know the
        # user already pointed this session at that endpoint, so its first
        # cached model is the most defensible default.
        ep = None
        if getattr(sess, "endpoint_url", ""):
            q = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True)
            if owner:
                from src.auth_helpers import owner_filter
                q = owner_filter(q, ModelEndpoint, owner)
            endpoints = q.all()
            for cand in endpoints:
                if _session_url_matches_endpoint(sess.endpoint_url or "", cand.base_url or ""):
                    ep = cand
                    break
        if not ep:
            return False
        if not is_chatgpt_subscription:
            try:
                from src.chatgpt_subscription import is_chatgpt_subscription_base
                is_chatgpt_subscription = is_chatgpt_subscription_base(getattr(ep, "base_url", "") or endpoint_url)
            except Exception:
                is_chatgpt_subscription = False
        try:
            cached = json.loads(ep.cached_models) if isinstance(ep.cached_models, str) else (ep.cached_models or [])
        except Exception as e:
            logger.warning("Failed to parse cached_models for endpoint %r", getattr(ep, "id", "?"), exc_info=e)
            cached = []
        if not cached:
            visible = []
        else:
            try:
                visible = _visible_models(cached, getattr(ep, "hidden_models", None))
            except Exception as e:
                logger.warning("Visible-model filter failed for endpoint %r", getattr(ep, "id", "?"), exc_info=e)
                visible = cached
        if current_model and current_model in {str(item).strip() for item in visible}:
            return False
        if is_chatgpt_subscription:
            live_models = []
            if getattr(ep, "provider_auth_id", None):
                try:
                    from src.chatgpt_subscription import fetch_available_models
                    from src.endpoint_resolver import resolve_endpoint_runtime
                    _base, api_key = resolve_endpoint_runtime(ep, owner=owner)
                    if api_key:
                        live_models = fetch_available_models(api_key)
                        if live_models:
                            ep.cached_models = json.dumps(live_models)
                            db.commit()
                except Exception as e:
                    logger.warning("Live-model recovery failed for endpoint %r", getattr(ep, "id", "?"), exc_info=e)
                    live_models = []
            # ChatGPT Subscription recovery must use the live Codex catalog.
            # Cached rows are only trusted above to avoid revalidating a model
            # that is already present in the visible picker list.
            cached = live_models
            if not cached:
                return False
            try:
                visible = _visible_models(cached, getattr(ep, "hidden_models", None))
            except Exception as e:
                logger.warning("Visible-model filter failed for endpoint %r", getattr(ep, "id", "?"), exc_info=e)
                visible = cached
            if current_model and current_model in {str(item).strip() for item in visible}:
                return False
        if not visible:
            return False
        model = visible[0]
        if not isinstance(model, str) or not model.strip():
            return False
        model = model.strip()
        # Persist so the next request, websocket reconnect, or page reload
        # picks up the same model (we'd otherwise re-pick on every send
        # and silently switch on the user if the cached order shifts).
        db_session_q = db.query(DBSession).filter(DBSession.id == session_id)
        if owner:
            db_session_q = db_session_q.filter(DBSession.owner == owner)
        db_session = db_session_q.first()
        if db_session:
            db_session.model = model
            db_session.updated_at = _utcnow_naive()
            db.commit()
        sess.model = model
        logger.info(
            "Recovered session model for %s — picked %r from endpoint %s",
            session_id, model, ep.id,
        )
        return True
    except Exception as e:
        db.rollback()
        logger.warning("Failed to recover empty session model for %s: %s", session_id, e)
        return False
    finally:
        db.close()


def _set_user_time_from_request(request: Request) -> None:
    """Copy browser timezone headers into the per-request context.

    This is intentionally ephemeral: it is used only while building prompts
    and running tools for this request. It is not persisted or logged.
    """
    try:
        tz_offset = request.headers.get("x-tz-offset")
        tz_name = request.headers.get("x-tz-name")
        from src.user_time import clear_user_time_context, set_user_tz_name, set_user_tz_offset

        clear_user_time_context()
        if tz_offset is not None:
            set_user_tz_offset(tz_offset)
        if tz_name:
            set_user_tz_name(tz_name)
    except Exception as e:
        logger.warning("Failed to apply request timezone headers", exc_info=e)


def setup_chat_routes(
    session_manager,
    chat_handler,
    chat_processor,
    memory_manager,
    research_handler,
    upload_handler,
    memory_vector=None,
    webhook_manager=None,
    skills_manager=None,
) -> APIRouter:
    router = APIRouter(tags=["chat"])

    # ------------------------------------------------------------------ #
    # POST /api/chat (non-streaming)
    # ------------------------------------------------------------------ #
    @router.post("/api/chat", response_model=Dict[str, str])
    async def chat_endpoint(request: Request, chat_request: ChatRequest) -> Dict[str, str]:
        _set_user_time_from_request(request)

        message = chat_request.message
        session = chat_request.session
        att_ids = chat_request.attachments or []
        use_web = chat_request.use_web
        use_research = chat_request.use_research
        time_filter = chat_request.time_filter
        preset_id = chat_request.preset_id
        incognito = bool(chat_request.incognito)

        # Verify the caller owns this session before loading it.
        # Without this, any authenticated user can post into another user's chat.
        # session_manager is passed so in-memory ghosts (no DB row yet) resolve
        # instead of 404-ing their owner.
        _verify_session_owner(request, session, session_manager)

        try:
            sess = session_manager.get_session(session)
        except (KeyError, SessionNotFoundError):
            raise HTTPException(404, f"Session '{session}' not found")
        owner = effective_user(request)
        # A private transcript must not become persistent because a later
        # request omits the flag. The UI starts a new chat when leaving Nobody.
        incognito = incognito or getattr(sess, "incognito", False)
        sess.incognito = incognito
        if _clear_orphaned_session_endpoint(sess, owner=owner):
            raise HTTPException(400, "Selected model endpoint was removed. Pick another model in Settings.")

        # Empty model + live endpoint = setup race (Issue #587). Repair from
        # the endpoint's cached model list before privilege checks, which
        # otherwise see "" and behave inconsistently with the allowlist.
        _recover_empty_session_model(sess, session, owner=owner)
        # Normalize BEFORE the privilege gate so the allowlist compares the
        # canonical model id (mirrors build_chat_context on the stream path).
        try:
            _norm = _normalize_model_id_from_cache(sess) or normalize_model_id(
                sess.endpoint_url, sess.model, owner=getattr(sess, "owner", None),
            )
        except Exception as e:
            logger.warning("Model normalization skipped for session %s: %s", session, e)
            _norm = None
        if _norm:
            sess.model = _norm
        if not getattr(sess, "model", "").strip():
            raise HTTPException(
                400,
                "No model selected for this chat. Open the model picker and choose one before sending.",
            )

        # Same allowed_models + daily-cap gate as chat_stream (mirror so the
        # non-streaming path can't be used to bypass).
        _enforce_chat_privileges(request, sess)
        # The stream path resolves endpoint-DB / refreshed provider auth here;
        # without it this path sends empty headers and 401s.
        resolve_session_auth(sess, session, owner=owner)

        # Mirror the chat_stream research privilege gate: a user without
        # can_use_research must not burn research tokens via this path.
        _privs = {}
        if owner and hasattr(request.app.state, "auth_manager") and request.app.state.auth_manager:
            _privs = request.app.state.auth_manager.get_privileges(owner) or {}
        if use_research and not _privs.get("can_use_research", True):
            raise HTTPException(403, "Your account is not allowed to use research.")
        if use_research:
            from src.settings import is_feature_enabled
            if not is_feature_enabled("deep_research"):
                raise HTTPException(403, "Deep research is disabled by the administrator.")

        from src.settings import get_setting
        tool_policy = build_effective_tool_policy(
            disabled_tools=get_setting("disabled_tools", []), last_user_message=message,
        )
        use_web = (
            tool_toggle_enabled(use_web)
            and _classify_tool_intent(message).category == "web"
            and not is_web_search_explicitly_denied(chat_request.allow_web_search)
            and not tool_policy.blocks("web_search")
            # Direct chat has no agent loop to handle named-site lookups.
            and can_presearch_message(message, allow_site_search=True)
            and not use_research
        )
        allow_tool_preprocessing = not tool_policy.block_all_tool_calls

        # Inline memory command
        memory_response = None
        if not tool_policy.blocks("manage_memory"):
            memory_response = await chat_handler.handle_memory_command(sess, message, owner=owner)
        if memory_response:
            return {"response": memory_response}

        # Build shared context (preset, preprocess, preface, compact)
        ctx = await build_chat_context(
            sess, request, chat_handler, chat_processor,
            message=message,
            session_id=session,
            preset_id=preset_id,
            att_ids=att_ids,
            use_web=use_web,
            time_filter=time_filter,
            incognito=incognito,
            webhook_manager=webhook_manager,
            allow_tool_preprocessing=allow_tool_preprocessing,
        )

        # Research injection
        research_blocked_by_policy = (
            tool_policy.blocks("trigger_research")
            or tool_policy.blocks("manage_research")
        )
        if use_research and not research_blocked_by_policy:
            try:
                _r_ep, _r_model, _r_headers = _resolve_research_endpoint(sess)
                research_ctx = await research_handler.call_research_service(
                    message, _r_ep, _r_model, llm_headers=_r_headers,
                    # Inline non-streaming chat requests sit behind reverse
                    # proxies with 60-120s idle timeouts. Keep this path short;
                    # full deep research belongs on the background panel path.
                    max_time=180,
                    max_rounds=2,
                )
                ctx.messages.insert(
                    len(ctx.preface),
                    untrusted_context_message("research context", research_ctx),
                )
            except Exception as e:
                logger.error(f"Research failed: {e}")

        reply = await llm_call_async(
            sess.endpoint_url,
            sess.model,
            ctx.messages,
            headers=sess.headers,
            temperature=ctx.preset.temperature,
            max_tokens=ctx.preset.max_tokens,
            prompt_type=preset_id,
            session_id=session,
        )
        _clean_reply, _clean_md = clean_thinking_for_save(reply, {"model": sess.model})
        sess.add_message(ChatMessage("assistant", _clean_reply, metadata=_clean_md))

        from core.database import update_session_last_accessed
        if not incognito:
            update_session_last_accessed(session)
            session_manager.save_sessions()

        # Background tasks (memory, webhook, auto-name)
        run_post_response_tasks(
            sess, session_manager, session, message, _clean_reply, None,
            ctx.uprefs, memory_manager, memory_vector, webhook_manager,
            character_name=ctx.preset.character_name,
            owner=ctx.user,
            incognito=incognito,
            allow_background_extraction=not tool_policy.block_all_tool_calls,
        )

        return {"response": _clean_reply}

    # ------------------------------------------------------------------ #
    # POST /api/chat_stream
    # ------------------------------------------------------------------ #
    @router.post("/api/chat_stream")
    async def chat_stream(request: Request) -> StreamingResponse:
        body = None
        _is_json = (request.headers.get("content-type", "").split(";")[0].strip().lower()
                    == "application/json")
        try:
            if _is_json:
                try:
                    body = await request.json()
                except json.JSONDecodeError as e:
                    raise HTTPException(400, f"Invalid JSON: {e}")
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(400, f"Request parsing error: {e}")

        _set_user_time_from_request(request)

        # Parse fields by content-type: JSON API callers send a JSON object
        # (a plain dict supports the same .get() access the form path uses
        # below), browser clients send FormData. Never force one parser onto
        # the other's wire format.
        if _is_json:
            form_data = body if isinstance(body, dict) else {}
        else:
            form_data = await request.form()
        message = form_data.get("message")
        session = form_data.get("session")
        attachments = form_data.get("attachments")
        use_web = form_data.get("use_web")
        use_research = form_data.get("use_research")
        time_filter = form_data.get("time_filter")
        preset_id = form_data.get("preset_id")
        # Issue #3229: API callers send JSON, not FormData.  Read from the
        # JSON body as fallback so callers who send {"allow_bash": true}
        # actually get bash enabled.
        allow_bash = form_data.get("allow_bash") or (body or {}).get("allow_bash")
        allow_web_search = form_data.get("allow_web_search")
        use_rag = form_data.get("use_rag")
        search_context = form_data.get("search_context")  # pre-fetched web search results (compare mode)
        compare_mode = str(form_data.get("compare_mode", "")).lower() == "true"
        incognito = str(form_data.get("incognito", "")).lower() == "true"
        # Plan mode is a real client toggle (/plan) backed by the read-only
        # tool allowlist and the PLAN_MODE_DIRECTIVE in the agent loop. Accept
        # both FormData and JSON callers.
        _plan_value = form_data.get("plan_mode", (body or {}).get("plan_mode", False))
        plan_mode = str(_plan_value).strip().lower() in ("1", "true", "yes", "on")
        chat_mode = str(form_data.get("mode", "")).lower()  # 'chat' or 'agent'
        # Workspace: confine the agent's file/shell tools to this folder.
        workspace, workspace_rejected = _resolve_request_workspace(
            request, form_data.get("workspace")
        )
        if workspace_rejected:
            raise HTTPException(409, "This workspace is unavailable. Select a folder before continuing.")
        # Plan mode is a modifier on agent mode — it only makes sense with tools.
        if plan_mode:
            chat_mode = "agent"
        # An approved plan being EXECUTED: the approval turn sends the checklist
        # back so we can pin it in context. This way a long plan on a weak model
        # survives history truncation — the agent can always re-read the plan.
        # Ignored while still proposing (plan_mode on). Capped so a huge plan
        # can't blow the prompt.
        approved_plan = ""
        if not plan_mode:
            approved_plan = str(form_data.get("approved_plan") or "").strip()[:8192]
            if approved_plan and form_data.get("workspace") and not workspace:
                raise HTTPException(409, "The approved workspace is unavailable. Select it and request a new plan.")
        # Did the USER explicitly pick agent mode? (vs. us auto-escalating
        # below). Skill extraction should only learn from real agent sessions,
        # not chats we quietly promoted for a notes/calendar intent.
        user_requested_agent = (chat_mode == "agent")
        _search_enabled = (
            web_search_enabled_for_turn(allow_web_search, use_web)
            and not requests_no_web(message)
            and not is_local_lookup(message)
        )
        # Intent auto-escalation: if the user is clearly asking the assistant
        # to create a todo, reminder, or calendar event, promote chat → agent
        # for this turn so the LLM has access to manage_notes / manage_calendar.
        # This is a LIGHT promotion — see the disabled_tools block below, which
        # withholds shell/code/file tools so the model doesn't try to `bash`
        # its way through a plain chat request (and fail, especially with the
        # shell disabled).
        auto_escalated = False
        _tool_intent = _classify_tool_intent(message) if isinstance(message, str) else None
        if chat_mode == "chat" and _tool_intent and _tool_intent.needs_tools:
            chat_mode = "agent"
            auto_escalated = True
            logger.info(
                "chat→agent auto-escalation: category=%s reason=%s",
                _tool_intent.category,
                _tool_intent.reason,
            )
        active_doc_id = str(form_data.get("active_doc_id") or "").strip()
        logger.info(f"[doc-inject] chat_mode={chat_mode}, active_doc_id={active_doc_id!r}")

        # Active document — when the user has a document open in the UI, the
        # frontend passes its id so "edit this", "summarize this", etc. resolve
        # to the real document instead of the agent inventing a new one.
        try:
            # Attachment-only sends: skip the message-required check when the
            # user has attached one or more files (the attachment IS the action).
            _has_atts = (
                bool(body and isinstance(body.get("attachments"), list) and body["attachments"])
                or bool(form_data.get("attachments"))
            )
            message, session = coerce_message_and_session(
                body, message, session, session_manager, allow_empty=_has_atts,
            )
            # Verify ownership AFTER coerce (which may resolve a default session)
            # but BEFORE loading. Prevents cross-user session hijack.
            # session_manager is passed so in-memory ghosts (no DB row yet)
            # resolve instead of 404-ing their owner.
            _verify_session_owner(request, session, session_manager)
            sess = session_manager.get_session(session)
            owner = effective_user(request)
            if workspace:
                _remember_workspace(sess, session, workspace)
            incognito = incognito or getattr(sess, "incognito", False)
            sess.incognito = incognito
            if _clear_orphaned_session_endpoint(sess, owner=owner):
                raise HTTPException(400, "Selected model endpoint was removed. Pick another model in Settings.")
            # Issue #587: picker shows a model from the endpoint cache but
            # s.model never made it onto the DB row (first-send race after
            # endpoint setup, or a previous endpoint delete/recreate). Pull
            # the first cached model off the matching endpoint so the
            # upstream isn't called with model="" (which surfaces as a
            # generic 401/503).
            _recover_empty_session_model(sess, session, owner=owner)
            if not getattr(sess, "model", "").strip():
                raise HTTPException(
                    400,
                    "No model selected for this chat. Open the model picker and choose one before sending.",
                )
            if (
                chat_mode == "chat"
                and isinstance(message, str)
                and (not _tool_intent or not _tool_intent.needs_tools)
                and _is_contextual_web_followup(message, sess)
            ):
                _tool_intent = ToolIntent(True, "web", "contextual web lookup follow-up")
                chat_mode = "agent"
                auto_escalated = True
                logger.info(
                    "chat→agent auto-escalation: category=%s reason=%s",
                    _tool_intent.category,
                    _tool_intent.reason,
                )
        except (KeyError, SessionNotFoundError) as e:
            raise HTTPException(404, str(e))
        except (ValueError, ValidationError):
            raise HTTPException(400, "Invalid request parameters")

        # ------------------------------------------------------------------ #
        # Privilege gates that must fire BEFORE any LLM work / token spend.
        #   1. allowed_models — reject if session.model isn't in the user's
        #      configured allowlist (empty list = "no restriction").
        #   2. max_messages_per_day — count user-role ChatMessage rows owned
        #      by this user in the last UTC day; 429 if at/over the cap.
        # Admins always have full privileges via get_privileges (returns
        # ADMIN_PRIVILEGES wholesale) so this is a no-op for them.
        _enforce_chat_privileges(request, sess)

        # Ensure session has auth headers
        resolve_session_auth(sess, session, owner=effective_user(request))

        # Check for research_pending BEFORE mode persist overwrites it
        do_research = str(use_research).lower() == "true"
        if use_research is None and not plan_mode:
            if get_session_mode(session) == 'research_pending':
                do_research = True
                logger.info(f"Session {session} in research_pending — auto-triggering research")
        # Plan mode must stay on the agent-loop path: research has its own
        # pipeline that never applies the plan-mode tool allowlist.
        if plan_mode:
            do_research = False

        att_ids = []
        if body and isinstance(body.get("attachments"), list):
            att_ids = [str(x) for x in body["attachments"]]
        elif attachments:
            try:
                att_ids = [str(x) for x in json.loads(attachments)]
            except Exception as e:
                logger.warning("Failed to parse attachments JSON, ignoring attachments", exc_info=e)

        no_memory = str(form_data.get("no_memory", "")).lower() == "true"
        _research_flags = {"do": do_research}  # Mutable container for generator scope
        # Build disabled-tools set from frontend toggles + user privileges
        disabled_tools = set()
        # Only disable bash when the caller *explicitly* set it to a falsy
        # value. When unset (None), defer to per-user privilege checks below.
        # Web search is per-turn opt-in: either the chat pre-search setting
        # (`use_web=true`) or agent web toggle (`allow_web_search=true`) must
        # explicitly enable it.
        if allow_bash is not None and str(allow_bash).lower() != "true":
            disabled_tools.update({"bash", "python"})
        _explicit_web_intent = bool(_tool_intent and _tool_intent.category == "web")
        if is_web_search_explicitly_denied(allow_web_search) or not _search_enabled:
            disabled_tools.update(WEB_TOOL_NAMES)
            # The browser is another way to search, including on ambiguous
            # requests the intent classifier does not recognize.
            disabled_tools.add("builtin_browser")
        if _explicit_web_intent or is_site_search(message):
            # A direct lookup/search request should not drift into personal
            # tools or shell fallbacks. It can only use web_search/web_fetch
            # when the request's explicit web setting enabled them.
            disabled_tools.update({
                "bash", "python",
                "search_chats", "manage_skills", "manage_memory",
                "read_file", "write_file", "edit_file",
                "create_document", "edit_document", "update_document",
                "manage_notes", "manage_calendar", "manage_tasks",
                "api_call",
            })
            # Site requests can use the browser subject to privileges below.
            if not _search_enabled or not is_site_search(message):
                disabled_tools.add("builtin_browser")
            if _search_enabled:
                disabled_tools.difference_update(WEB_TOOL_NAMES)
            else:
                disabled_tools.update(WEB_TOOL_NAMES)
        elif _search_enabled:
            disabled_tools.difference_update(WEB_TOOL_NAMES)

        # Nobody/incognito mode: deny tools that would expose the user's
        # persistent memory, past chats, or other identity-linked data.
        if incognito:
            disabled_tools.update({
                "manage_memory",      # persistent memory store
                "search_chats",       # past chat history
                "manage_skills",      # skill presets tied to user
            })

        # Enforce per-user privileges
        _privs = {}
        _user = owner
        if _user and hasattr(request.app.state, 'auth_manager') and request.app.state.auth_manager:
            _privs = request.app.state.auth_manager.get_privileges(_user)
        if _privs:
            if not _privs.get("can_use_bash", True):
                disabled_tools.update({"bash", "python", "read_file", "write_file"})
            if not _privs.get("can_use_browser", True):
                disabled_tools.add("builtin_browser")
            if not _privs.get("can_use_documents", True):
                disabled_tools.update({"create_document", "edit_document", "update_document", "suggest_document"})
            if not _privs.get("can_generate_images", True):
                disabled_tools.add("generate_image")
            if not _privs.get("can_manage_memory", True):
                disabled_tools.update({"manage_memory", "manage_skills"})
            if not _privs.get("can_use_research", True):
                _research_flags["do"] = False
            if not _privs.get("can_use_agent", True):
                chat_mode = 'chat'
        from src.settings import is_feature_enabled
        if not is_feature_enabled("deep_research"):
            _research_flags["do"] = False
        # Global admin disabled tools
        from src.settings import get_setting
        _global_disabled = get_setting("disabled_tools", [])
        if _global_disabled and isinstance(_global_disabled, list):
            disabled_tools.update(_global_disabled)

        # Light auto-escalation: the user is in chat mode and just expressed a
        # notes/calendar intent. Grant the relevant managers but withhold
        # the heavy "do things on the computer" tools — otherwise the model
        # tries to shell out for a request that never needed it, then fails
        # (and looks broken when the shell is disabled).
        if auto_escalated:
            disabled_tools.update({"bash", "python", "read_file", "write_file"})
            # Only explicit navigation may use the browser from plain chat.
            # Never undo a browser denial from user or admin policy.
            if not (_search_enabled and _explicit_web_intent and requests_site_navigation(message)):
                disabled_tools.add("builtin_browser")

        # Disable document tools in compare sessions — they break the pane UI
        if sess.name and sess.name.startswith("[CMP]"):
            disabled_tools.update({"create_document", "edit_document", "update_document"})

        # Compare mode: disable tools based on compare type
        if compare_mode:
            _compare_strip = {
                "create_document", "edit_document", "update_document",
                "chat_with_model", "create_session", "list_sessions",
                "send_to_session",
                "pipeline", "manage_session", "manage_memory", "list_models",
                "generate_image", "ui_control",
            }
            disabled_tools.update(_compare_strip)
            # In chat mode compare, disable ALL agent tools (no bash, python, file ops)
            if chat_mode == 'chat':
                disabled_tools.update({"bash", "python", "read_file", "write_file", "web_search", "web_fetch", "search_chats", "manage_tasks"})

        # Plan mode: investigate read-only, propose a plan, don't mutate. Block
        # every tool not on the read-only allowlist. (stream_agent_loop enforces
        # this again + drops MCP, so this is belt-and-suspenders.)
        if plan_mode:
            apply_plan_restrictions(disabled_tools)

        tool_policy = build_effective_tool_policy(
            disabled_tools=disabled_tools,
            last_user_message=message,
        )
        disabled_tools = tool_policy.all_disabled_names()
        # FormData sends strings, including the truthy string "false".
        # Tool visibility alone can't guarantee that the model actually checks
        # current facts. Reuse chat pre-search once for standalone lookups.
        use_web = (
            _search_enabled and chat_mode == "agent" and _explicit_web_intent
            and not (att_ids or active_doc_id or approved_plan or plan_mode or incognito)
            and can_presearch_message(message)
            and not tool_policy.blocks("web_search")
            and not _research_flags["do"]
            and not search_context
        )
        if requests_no_web(message) or is_local_lookup(message):
            search_context = None
        allow_tool_preprocessing = not tool_policy.block_all_tool_calls

        # Inline "remember: ..." commands. The UI streams through this endpoint,
        # so handling them only in /api/chat made the command dead. The handler
        # appends the user + assistant turns itself, so answer before
        # build_chat_context adds the user message a second time.
        if not tool_policy.blocks("manage_memory"):
            _mem_reply = await chat_handler.handle_memory_command(sess, message, owner=owner)
            if _mem_reply:
                _mem_id = None
                _mem_user_id = None
                try:
                    _md = getattr(sess.history[-1], "metadata", None)
                    _mem_id = _md.get("_db_id") if isinstance(_md, dict) else None
                    for _m in reversed(sess.history):
                        if getattr(_m, "role", None) == "user":
                            _umd = getattr(_m, "metadata", None)
                            _mem_user_id = _umd.get("_db_id") if isinstance(_umd, dict) else None
                            break
                except (IndexError, AttributeError):
                    pass

                async def _memory_stream() -> AsyncGenerator[str, None]:
                    if _mem_user_id:
                        yield f'data: {json.dumps({"type": "user_message_saved", "id": _mem_user_id})}\n\n'
                    yield f'data: {json.dumps({"delta": _mem_reply})}\n\n'
                    if _mem_id:
                        yield f'data: {json.dumps({"type": "message_saved", "id": _mem_id})}\n\n'
                    yield "data: [DONE]\n\n"

                return StreamingResponse(_memory_stream(), media_type="text/event-stream")

        # Build shared context (stream path uses enhanced_message for context preface)
        ctx = await build_chat_context(
            sess, request, chat_handler, chat_processor,
            message=message,
            session_id=session,
            preset_id=preset_id,
            att_ids=att_ids,
            use_web=use_web,
            use_rag=use_rag,
            time_filter=time_filter,
            incognito=incognito,
            no_memory=no_memory,
            search_context=search_context,
            compare_mode=compare_mode,
            webhook_manager=webhook_manager,
            use_enhanced_message=True,
            # Skills index only ships when the model can actually call
            # manage_skills (agent mode). In plain chat or incognito the
            # index would be useless / unwanted noise.
            agent_mode=(chat_mode == "agent"),
            allow_document_creation=not tool_policy.blocks("create_document"),
            display_command=str(form_data.get("display_command") or "")[:8192],
            invoked_skill=str(form_data.get("invoked_skill") or "")[:128],
            allow_tool_preprocessing=allow_tool_preprocessing,
        )

        # The live user bubble needs the persisted row id so delete/edit can
        # target it; without this, deleting a just-sent user message removed
        # only the assistant row and the user turn came back on reload.
        _user_msg_id = None
        for _m in reversed(sess.history):
            if getattr(_m, "role", None) == "user":
                _md = getattr(_m, "metadata", None)
                _user_msg_id = _md.get("_db_id") if isinstance(_md, dict) else None
                break


        # Query active document — prefer explicit ID from frontend, fall back to session lookup
        active_doc = None
        _doc_db = SessionLocal()
        try:
            if active_doc_id:
                logger.info(f"[doc-inject] active_doc_id from frontend: {active_doc_id}")
                # Scope to the caller's documents. The session and in-memory
                # fallbacks below are already owner/session-bound; this
                # explicit-id path looked up by id alone, so a user could
                # inject another user's document by passing its id.
                _doc_q = _doc_db.query(DBDocument).filter(DBDocument.id == active_doc_id)
                active_doc = _owner_session_filter(_doc_q, ctx.user).first()
                if active_doc:
                    doc_session = active_doc.session_id
                    doc_owner = getattr(active_doc, "owner", None)
                    if doc_owner and ctx.user and doc_owner != ctx.user:
                        logger.warning(
                            "[doc-inject] ignoring active_doc_id %s owned by another user",
                            active_doc_id,
                        )
                        active_doc = None
                    else:
                        # NOTE: previously dropped the doc when doc.session_id
                        # != current chat session — but that broke the common
                        # case of "open a document from one chat, ask a
                        # different chat to write into it". The frontend only
                        # sends active_doc_id for docs currently visible in
                        # the UI, and we already owner-checked above, so trust
                        # the explicit signal. We just log the mismatch and
                        # re-bind the doc to the current session so future
                        # turns find it via the session-fallback path too.
                        if doc_session and doc_session != session:
                            logger.info(
                                "[doc-inject] cross-session active_doc_id %s (was session %s, now %s) — accepting and rebinding",
                                active_doc_id, doc_session, session,
                            )
                            try:
                                active_doc.session_id = session
                                _doc_db.commit()
                            except Exception as _e:
                                _doc_db.rollback()
                                logger.warning(f"[doc-inject] session rebind failed: {_e}")
                        logger.info(f"[doc-inject] found by ID: title={active_doc.title!r}, lang={active_doc.language!r}, is_active={active_doc.is_active}, content_len={len(active_doc.current_content or '')}")
                else:
                    logger.warning(f"[doc-inject] NOT FOUND by ID {active_doc_id}")
            if not active_doc:
                _session_doc_q = _doc_db.query(DBDocument).filter(
                    DBDocument.session_id == session,
                    DBDocument.is_active == True
                )
                active_doc = _owner_session_filter(_session_doc_q, ctx.user).order_by(DBDocument.updated_at.desc()).first()
                if active_doc:
                    logger.info(f"[doc-inject] found by session fallback: title={active_doc.title!r}")
            # Last resort: the document the agent itself just created/edited
            # (tracked in-memory by the tool layer). This rescues docs that
            # got orphaned from their session (session_id NULL) — otherwise
            # neither lookup above can associate them with this conversation,
            # so the agent never sees what it just wrote. Guarded so we never
            # leak a doc that belongs to a DIFFERENT session.
            if not active_doc:
                try:
                    from src.agent_tools.document_tools import get_active_document
                    _mem_id = get_active_document()
                    if _mem_id:
                        _mem_q = _doc_db.query(DBDocument).filter(DBDocument.id == _mem_id)
                        cand = _owner_session_filter(_mem_q, ctx.user).first()
                        if cand and (not cand.session_id or cand.session_id == session):
                            active_doc = cand
                            logger.info(f"[doc-inject] found by in-memory active id: title={active_doc.title!r} (session_id={cand.session_id!r})")
                except Exception as _e:
                    logger.debug(f"[doc-inject] in-memory fallback failed: {_e}")
            if not active_doc:
                logger.info(f"[doc-inject] no active doc for session {session}")
            if active_doc:
                _doc_db.expunge(active_doc)
        except Exception as e:
            logger.warning(f"Failed to query active document: {e}")
        finally:
            _doc_db.close()

        research_blocked_by_policy = bool(
            tool_policy.blocks("trigger_research")
            or tool_policy.blocks("manage_research")
        )
        effective_do_research = bool(
            do_research and _research_flags["do"] and not research_blocked_by_policy
        )

        # Persist session mode after policy/privilege gates so blocked research
        # turns remain ordinary chat/agent streams and saved messages.
        _effective_mode = 'research' if effective_do_research else (chat_mode or 'chat')
        if _effective_mode in ('agent', 'research', 'chat'):
            set_session_mode(session, _effective_mode)

        async def stream_with_save() -> AsyncGenerator[str, None]:
            # _effective_mode is read-only here; closure captures it from
            # the outer scope. (Was `nonlocal` but never reassigned.)
            research_sources = None
            web_sources = ctx.web_sources

            # Register active stream for partial-save safety net
            _active_streams[session] = {"status": "streaming", "partial": "", "query": message, "is_research": effective_do_research, "mode": _effective_mode}

            if _user_msg_id:
                yield f'data: {json.dumps({"type": "user_message_saved", "id": _user_msg_id})}\n\n'

            if ctx.preprocessed.attachment_meta:
                yield f"data: {json.dumps({'type': 'attachments', 'data': ctx.preprocessed.attachment_meta})}\n\n"

            # Announce any docs auto-created during preprocess (e.g. fillable
            # PDF → editable markdown) so the editor pane switches to them
            # before the model starts streaming.
            for _opened in ctx.auto_opened_docs:
                yield (
                    f'data: {json.dumps({"type": "doc_update", **_opened})}\n\n'
                )

            if ctx.rag_sources:
                yield f"data: {json.dumps({'type': 'rag_sources', 'data': ctx.rag_sources})}\n\n"

            if web_sources:
                yield f"data: {json.dumps({'type': 'web_sources', 'data': web_sources})}\n\n"

            # Emit which memories were injected into context (captured before stream)
            if ctx.used_memories:
                yield f"data: {json.dumps({'type': 'memories_used', 'data': ctx.used_memories})}\n\n"

            # Run research as a background task (survives page refresh)
            if effective_do_research:
                _r_ep, _r_model, _r_headers = _resolve_research_endpoint(sess)
                _auth_keys = list(_r_headers.keys()) if _r_headers else []
                logger.info(f"Research endpoint resolved: model={_r_model}, endpoint={redact_url(_r_ep)}, auth_keys={_auth_keys}, sess_headers_keys={list(sess.headers.keys()) if isinstance(sess.headers, dict) else type(sess.headers)}")

                # Clarification round: only for very short/vague queries on first research message.
                # Skip in compare mode — each pane is a fresh session, so every one would
                # ask clarifying questions and the user would have to answer each pane
                # separately, breaking the parallel comparison.
                _prior_json = research_handler._get_session_json(session)
                _history_len = len(sess.history) if hasattr(sess, 'history') else 0
                _is_first_research = not _prior_json and _history_len <= 2 and not compare_mode

                if _is_first_research:
                    logger.info(f"First research message — asking clarifying questions for: {message[:60]}")
                    yield f'data: {json.dumps({"type": "model_info", "model": sess.model, "suffix": "Research"})}\n\n'
                    # Set DB mode to research_pending so the NEXT message auto-triggers research
                    if not incognito:
                        set_session_mode(session, "research_pending")
                    ctx.messages.insert(0, {"role": "system", "content":
                        "The user wants to start deep web research. Before searching, ask 2-3 brief "
                        "clarifying questions to understand exactly what they want to know. For example: "
                        "what aspects matter most, are they comparing to something, what's their context "
                        "(moving, traveling, curiosity). Be conversational. Keep it short."
                    })
                    _skip_research = True
                else:
                    _skip_research = False

                if not _skip_research:
                    # Phase 2: Start actual research
                    def _on_research_done(_sid, _result, _sources, _findings):
                        """Persist research to DB when background task finishes."""
                        if incognito:
                            return
                        try:
                            _s = session_manager.get_session(_sid)
                            if not _s:
                                logger.warning(f"Session {_sid} expired before research completed")
                                return
                            _md = {"research": True, "model": _s.model}
                            if _sources:
                                _md["research_sources"] = _sources
                            if _findings:
                                _md["research_findings"] = _findings
                            _clean_res, _md = clean_thinking_for_save(_result, _md)
                            _s.add_message(ChatMessage("assistant", _clean_res, metadata=_md))
                            session_manager.save_sessions()
                            logger.info(f"Research result persisted to DB for session {_sid}")
                        except Exception as _e:
                            logger.error(f"Failed to persist research to DB: {_e}")

                    # Check for prior research to continue from
                    _prior_report = ""
                    _prior_findings = None
                    _prior_urls = None
                    _prior_json = research_handler._get_session_json(session)
                    if _prior_json:
                        _prior_report = _prior_json.get("raw_report", "")
                        _prior_findings = _prior_json.get("raw_findings")
                        _src_urls = {s.get("url", "") for s in (_prior_json.get("sources") or []) if s.get("url")}
                        _prior_urls = _src_urls if _src_urls else None
                        if _prior_report:
                            logger.info(f"Continuing research for session {session} with {len(_src_urls)} prior URLs")

                    # Synthesize conversation into a focused research query
                    _research_query = await research_handler.synthesize_query(
                        sess, message, _r_ep, _r_model, _r_headers,
                    )
                    logger.info(f"Research query: {_research_query[:120]}")

                    research_handler.start_research(
                        session, _research_query, _r_ep, _r_model,
                        llm_headers=_r_headers,
                        prior_report=_prior_report,
                        prior_findings=_prior_findings,
                        prior_urls=_prior_urls,
                        on_complete=_on_research_done,
                        owner=_user,
                        ephemeral=bool(incognito),
                    )

                    _heartbeat_counter = 0
                    _last_progress = {}
                    _sent_avg = False
                    while True:
                        status = research_handler.get_status(session)
                        if not status or status["status"] != "running":
                            break
                        progress = status.get("progress", {})
                        if progress and progress != _last_progress:
                            _last_progress = progress
                            if not _sent_avg:
                                _sent_avg = True
                                progress = dict(progress)
                                progress["started_at"] = status.get("started_at")
                                avg = status.get("avg_duration")
                                if avg:
                                    progress["avg_duration"] = avg
                            yield f"data: {json.dumps({'type': 'research_progress', 'data': progress})}\n\n"
                            _heartbeat_counter = 0
                        else:
                            _heartbeat_counter += 1
                            yield f": heartbeat {_heartbeat_counter}\n\n"
                        await asyncio.sleep(1.0)

                    research_sources = research_handler.get_sources(session)
                    if research_sources:
                        yield f"data: {json.dumps({'type': 'research_sources', 'data': research_sources})}\n\n"

                    research_findings = research_handler.get_raw_findings(session)
                    if research_findings:
                        yield f"data: {json.dumps({'type': 'research_findings', 'data': research_findings})}\n\n"

                    # Signal frontend to fetch and render the research result
                    yield f"data: {json.dumps({'type': 'research_done', 'data': {'session_id': session}})}\n\n"
                    yield "data: [DONE]\n\n"
                    research_handler.clear_result(session)
                    _stream_set(session, status="done")
                    _active_streams.pop(session, None)
                    return

            messages = _ensure_current_request_is_latest_user(ctx.messages, message)

            # Auto-compact notification
            if ctx.was_compacted:
                yield f"data: {json.dumps({'type': 'compacted', 'context_length': ctx.context_length})}\n\n"
            if ctx.context_trimmed and not ctx.was_compacted:
                yield f"data: {json.dumps({'type': 'context_trimmed', 'data': {'context_length': ctx.context_length, 'messages_before': ctx.context_messages_before_trim, 'messages_after': ctx.context_messages_after_trim, 'tokens_before': ctx.context_tokens_before_trim, 'tokens_after': ctx.context_tokens_after_trim}})}\n\n"

            full_response = ""
            thinking_response = ""
            last_metrics = None

            # Configured fallback chain for the default chat model. Tried in
            # order if the session's primary model fails before producing
            # output. Resolved once per request.
            try:
                from src.endpoint_resolver import resolve_chat_fallback_candidates
                _fallback_candidates = resolve_chat_fallback_candidates(owner=_user)
            except Exception as e:
                logger.warning("Chat fallback candidates unresolved for session %s: %s", session, e)
                _fallback_candidates = []
            # A fallback must never answer with a model the caller's allowlist
            # forbids — otherwise a restricted user reaches a blocked model by
            # letting the primary fail. None = unrestricted (single-user /
            # admin / unconfigured), so the chain passes through untouched.
            try:
                _allowed_fb = _allowed_models_for_request(request)
            except HTTPException:
                raise
            except Exception as e:
                logger.warning("Fallback allowlist lookup failed; failing closed for session %s", session, exc_info=e)
                raise HTTPException(401, "Authentication required")
            if _allowed_fb is not None:
                _fallback_candidates = [
                    _cand for _cand in _fallback_candidates
                    if len(_cand) > 1 and _cand[1] in _allowed_fb
                ]

            # Send model name early so the frontend can show it during streaming
            _model_suffix = "Research" if effective_do_research else None
            _model_info = {"type": "model_info", "model": sess.model}
            if _model_suffix:
                _model_info["suffix"] = _model_suffix
            if ctx.preset.character_name:
                _model_info["character_name"] = ctx.preset.character_name
            yield f'data: {json.dumps(_model_info)}\n\n'

            if _is_image_generation_session(sess, owner=_user):
                from src.settings import get_setting
                if tool_policy.blocks("generate_image"):
                    _blocked_msg = tool_policy.reason_for("generate_image")
                    yield f'data: {json.dumps({"delta": _blocked_msg})}\n\n'
                    yield "data: [DONE]\n\n"
                    _active_streams.pop(session, None)
                    return
                if not get_setting("image_gen_enabled", True):
                    yield f'data: {json.dumps({"delta": "Image generation is disabled by the administrator."})}\n\n'
                    yield "data: [DONE]\n\n"
                    _active_streams.pop(session, None)
                    return
                from src.ai_interaction import do_generate_image
                _user_msg = message or ""
                yield f'data: {json.dumps({"type": "tool_start", "tool": "generate_image", "command": _user_msg[:100]})}\n\n'
                yield ": heartbeat\n\n"
                _img_result = await do_generate_image(f"{_user_msg}\n{sess.model}", session, owner=_user, ephemeral=bool(incognito))
                _img_output = _img_result.get("results", _img_result.get("error", ""))
                _img_tool_data = {"type": "tool_output", "tool": "generate_image", "command": _user_msg[:100], "output": _img_output, "exit_code": 0 if "error" not in _img_result else 1}
                for _k in ("image_url", "image_id", "image_prompt", "image_model", "image_size", "image_quality"):
                    if _k in _img_result:
                        _img_tool_data[_k] = _img_result[_k]
                yield f'data: {json.dumps(_img_tool_data)}\n\n'
                _desc = _img_result.get("results", _img_result.get("error", "Image generation complete"))
                full_response = _desc
                yield f'data: {json.dumps({"delta": _desc})}\n\n'
                # Save to session history
                if not incognito:
                    _ev = {"round": 1, "tool": "generate_image", "command": _user_msg[:100], "output": _img_output, "exit_code": 0 if "error" not in _img_result else 1}
                    for _ek in ("image_url", "image_id", "image_prompt", "image_model", "image_size", "image_quality"):
                        if _img_result.get(_ek):
                            _ev[_ek] = _img_result[_ek]
                    sess.add_message(ChatMessage("assistant", full_response, metadata={"tool_events": [_ev], "model": sess.model}))
                    session_manager.save_sessions()
                yield f'data: {json.dumps({"type": "metrics", "data": {"total_time": 0}})}\n\n'
                yield "data: [DONE]\n\n"
                _active_streams.pop(session, None)
                return
            elif chat_mode == "chat":
                _chat_start = time.time()
                _answered_by = None  # set if the selected model failed and a fallback answered
                _requested_model = sess.model
                _actual_model = None
                # ── Chat mode: call stream_llm directly, NO tools, NO document access ──
                try:
                    _chat_candidates = [(sess.endpoint_url, sess.model, sess.headers)] + _fallback_candidates
                    async for chunk in stream_llm_with_fallback(
                        _chat_candidates,
                        messages,
                        temperature=ctx.preset.temperature,
                        # Respect the preset; 0/unset = let the server decide (no
                        # cap), matching agent mode. The old hard 4096 fallback
                        # truncated reasoning models mid-<think> — they'd burn the
                        # whole budget thinking and never emit the answer (seen in
                        # Compare on heavy generation prompts).
                        max_tokens=ctx.preset.max_tokens,
                        prompt_type=preset_id,
                        tools=None,
                        session_id=session,
                    ):
                        if chunk.startswith("data: ") and not chunk.startswith("data: [DONE]"):
                            try:
                                data = json.loads(chunk[6:])
                                if "delta" in data:
                                    # Reasoning tokens arrive flagged thinking:true.
                                    # Forward them so the client can show a thinking
                                    # indicator, but don't fold them into the saved
                                    # reply (mirrors the rewrite path below).
                                    if data.get("thinking"):
                                        thinking_response += data["delta"]
                                    else:
                                        full_response += data["delta"]
                                        _stream_set(session, partial=full_response)
                                    yield chunk
                                elif data.get("type") == "fallback":
                                    # Selected model failed; a fallback answered.
                                    # Forward the notice and remember the real model.
                                    _answered_by = data.get("answered_by") or _answered_by
                                    _actual_model = _actual_model or _answered_by
                                    data["selected_model"] = data.get("selected_model") or _requested_model
                                    yield chunk
                                elif data.get("type") == "model_actual":
                                    _actual_model = data.get("model") or _actual_model
                                    data["requested_model"] = _requested_model
                                    yield f'data: {json.dumps(data)}\n\n'
                                elif data.get("type") == "usage":
                                    last_metrics = data.get("data", {})
                                    _reported_model = last_metrics.get("model")
                                    last_metrics["requested_model"] = _requested_model
                                    last_metrics["model"] = _reported_model or _actual_model or _answered_by or _requested_model
                                    if ctx.context_trimmed:
                                        last_metrics["context_trimmed"] = True
                                        last_metrics["context_messages_before_trim"] = ctx.context_messages_before_trim
                                        last_metrics["context_messages_after_trim"] = ctx.context_messages_after_trim
                                        last_metrics["context_tokens_before_trim"] = ctx.context_tokens_before_trim
                                        last_metrics["context_tokens_after_trim"] = ctx.context_tokens_after_trim
                                    if ctx.context_length and last_metrics.get("input_tokens"):
                                        pct = min(round((last_metrics["input_tokens"] / ctx.context_length) * 100, 1), 100.0)
                                        last_metrics["context_percent"] = pct
                                        last_metrics["context_length"] = ctx.context_length
                                    # The frontend reads `tokens_per_second`; the raw usage event
                                    # carries the backend's true gen speed as `gen_tps` (llama.cpp
                                    # timings). Map it through so this direct-chat path shows real
                                    # t/s instead of "n/a" → falling back to a bare token count.
                                    if last_metrics.get("gen_tps") and not last_metrics.get("tokens_per_second"):
                                        last_metrics["tokens_per_second"] = last_metrics["gen_tps"]
                                        last_metrics["tps_source"] = "backend"
                                    # Wall-clock response time for the stats popup ("Time").
                                    last_metrics.setdefault("response_time", round(time.time() - _chat_start, 2))
                                    yield f'data: {json.dumps({"type": "metrics", "data": last_metrics})}\n\n'
                            except json.JSONDecodeError:
                                yield chunk
                        elif chunk.startswith("event: error"):
                            logger.warning(f"Stream error for {sess.model} on {sess.endpoint_url}: {chunk!r}")
                            yield chunk
                        elif chunk.startswith("event: "):
                            yield chunk
                        elif chunk == "data: [DONE]\n\n":
                            # Generate fallback metrics if LLM didn't send usage
                            if not last_metrics and full_response:
                                _elapsed = time.time() - _chat_start
                                _est_in = estimate_tokens(messages)
                                _est_out = len(full_response) // 4
                                _tps = round(_est_out / _elapsed, 2) if _elapsed > 0 else 0
                                _ctx_pct = min(round((_est_in / ctx.context_length) * 100, 1), 100.0) if ctx.context_length else 0
                                last_metrics = {
                                    "response_time": round(_elapsed, 2),
                                    "input_tokens": _est_in,
                                    "output_tokens": _est_out,
                                    "tokens_per_second": _tps,
                                    "context_percent": _ctx_pct,
                                    "context_length": ctx.context_length,
                                    "model": _actual_model or _answered_by or _requested_model,
                                    "requested_model": _requested_model,
                                    "usage_source": "estimated",
                                }
                                yield f'data: {json.dumps({"type": "metrics", "data": last_metrics})}\n\n'
                            if full_response:
                                _metrics_to_save = dict(last_metrics or {})
                                if thinking_response.strip() and not _metrics_to_save.get("thinking"):
                                    _metrics_to_save["thinking"] = thinking_response.strip()
                                _saved_id = save_assistant_response(
                                    sess, session_manager, session, full_response, _metrics_to_save,
                                    character_name=ctx.preset.character_name,
                                    web_sources=web_sources,
                                    rag_sources=ctx.rag_sources,
                                    research_sources=research_sources,
                                    used_memories=ctx.used_memories,
                                    do_research=effective_do_research,
                                    incognito=incognito,
                                )
                                if _saved_id:
                                    yield f'data: {json.dumps({"type": "message_saved", "id": _saved_id})}\n\n'
                                run_post_response_tasks(
                                    sess, session_manager, session, message, full_response,
                                    _metrics_to_save, ctx.uprefs, memory_manager, memory_vector, webhook_manager,
                                    incognito=incognito, compare_mode=compare_mode,
                                    character_name=ctx.preset.character_name,
                                    owner=_user,
                                    allow_background_extraction=not plan_mode and not tool_policy.block_all_tool_calls,
                                )
                            _stream_set(session, status="done")
                            yield chunk
                except (asyncio.CancelledError, GeneratorExit):
                    if full_response:
                        logger.info("Client disconnected mid-stream (chat mode) for session %s, saving partial (%d chars)", session, len(full_response))
                    _save_partial_response(
                        sess, session_manager, full_response,
                        model=_actual_model or _answered_by or _requested_model,
                        requested_model=_requested_model,
                        incognito=incognito,
                    )
                    raise
                finally:
                    _active_streams.pop(session, None)
            else:
                # ── Agent mode: full agent loop with tools ──
                _agent_rounds = 0
                _agent_tool_calls = 0
                _answered_by = None  # set if the selected model failed and a fallback answered
                _requested_model = sess.model
                _actual_model = None
                try:
                    from src.settings import get_setting
                    # Per-message tool budget from settings; guard defensively in
                    # case settings.json was hand-edited to a non-numeric value
                    # (the HTTP admin endpoint validates, but direct edits bypass
                    # it). 0 = unlimited, matching auth_routes set_settings().
                    try:
                        _tool_budget = int(get_setting("agent_max_tool_calls", 0))
                    except (TypeError, ValueError):
                        _tool_budget = 0
                    # The Settings panel exposes a per-message round cap. 0 =
                    # unlimited (the loop's own loop-breakers still bound it).
                    try:
                        _max_rounds = int(get_setting("agent_max_rounds", 0))
                    except (TypeError, ValueError):
                        _max_rounds = 0
                    _max_rounds = max(0, min(200, _max_rounds))

                    _forced_tools = None
                    if _search_enabled:
                        _forced_tools = set(WEB_TOOL_NAMES)

                    checkpoint = None
                    if workspace and not incognito and _user_msg_id and not plan_mode:
                        checkpoint = RunCheckpoint(session, _md, workspace)
                        recovery = recovery_context(sess.history, _user_msg_id, workspace, message)
                        if recovery:
                            from src.agent.intent import _insert_before_latest_user
                            messages = _insert_before_latest_user(messages, recovery)

                    async for chunk in stream_agent_loop(
                        sess.endpoint_url,
                        sess.model,
                        messages,
                        headers=sess.headers,
                        temperature=ctx.preset.temperature,
                        max_tokens=ctx.preset.max_tokens,
                        prompt_type=preset_id,
                        max_tool_calls=_tool_budget,
                        max_rounds=_max_rounds,
                        context_length=ctx.context_length,
                        active_document=active_doc,
                        session_id=session,
                        disabled_tools=disabled_tools if disabled_tools else None,
                        tool_policy=tool_policy,
                        owner=_user,
                        fallbacks=_fallback_candidates,
                        plan_mode=plan_mode,
                        approved_plan=approved_plan or None,
                        workspace=workspace or None,
                        forced_tools=_forced_tools,
                        initial_web_sources=web_sources,
                        uploaded_files=ctx.uploaded_files,
                        incognito=incognito,
                    ):
                        if chunk.startswith("data: ") and not chunk.startswith("data: [DONE]"):
                            try:
                                data = json.loads(chunk[6:])
                                if "delta" in data:
                                    # Reasoning tokens arrive flagged thinking:true.
                                    # Forward them for the live indicator, but keep
                                    # them out of the saved reply (same as chat mode).
                                    if data.get("thinking"):
                                        thinking_response += data["delta"]
                                    else:
                                        full_response += data["delta"]
                                        _stream_set(session, partial=full_response)
                                    yield chunk
                                elif data.get("type") == "web_sources":
                                    web_sources = data.get("data", [])
                                    yield chunk
                                elif data.get("type") in (
                                    "tool_start", "tool_output", "agent_step", "tool_progress",
                                    "subagent_spawned", "subagent_updated", "subagent_finished",
                                    "doc_stream_open", "doc_stream_delta",
                                    "doc_update", "doc_suggestions", "ui_control",
                                    "rounds_exhausted", "budget_exceeded",
                                    "loop_breaker_triggered",
                                    "intent_nudge_exhausted",
                                    "ask_user",
                                    "plan_update", "plan_generated", "teacher_takeover", "escalation_failed",
                                ):
                                    if checkpoint and data.get("type") in ("tool_start", "tool_output"):
                                        await checkpoint.update(data)
                                    if data.get("type") == "agent_step":
                                        _agent_rounds = max(_agent_rounds, data.get("round", 1))
                                    elif data.get("type") == "tool_start":
                                        _agent_tool_calls += 1
                                    yield chunk
                                elif data.get("type") == "fallback":
                                    # Selected model failed; a fallback answered.
                                    # Forward the notice and remember the real
                                    # model so metrics reflect it, not the masked
                                    # selected model.
                                    _answered_by = data.get("answered_by") or _answered_by
                                    _actual_model = _actual_model or _answered_by
                                    data["selected_model"] = data.get("selected_model") or _requested_model
                                    yield chunk
                                elif data.get("type") == "model_actual":
                                    _actual_model = data.get("model") or _actual_model
                                    data["requested_model"] = _requested_model
                                    yield f'data: {json.dumps(data)}\n\n'
                                elif data.get("type") == "metrics":
                                    last_metrics = data.get("data", {})
                                    _reported_model = last_metrics.get("model")
                                    last_metrics["requested_model"] = last_metrics.get("requested_model") or _requested_model
                                    last_metrics["model"] = _reported_model or _actual_model or _answered_by or _requested_model
                                    if ctx.context_trimmed:
                                        last_metrics["context_trimmed"] = True
                                        last_metrics["context_messages_before_trim"] = ctx.context_messages_before_trim
                                        last_metrics["context_messages_after_trim"] = ctx.context_messages_after_trim
                                        last_metrics["context_tokens_before_trim"] = ctx.context_tokens_before_trim
                                        last_metrics["context_tokens_after_trim"] = ctx.context_tokens_after_trim
                                    yield f'data: {json.dumps({"type": "metrics", "data": last_metrics})}\n\n'
                            except json.JSONDecodeError:
                                yield chunk
                        elif chunk.startswith("event: "):
                            yield chunk
                        elif chunk == "data: [DONE]\n\n":
                            _has_tool_events = bool((last_metrics or {}).get("tool_events"))
                            if full_response or _has_tool_events:
                                _response_to_save = full_response or "Done."
                                _metrics_to_save = dict(last_metrics or {})
                                if thinking_response.strip() and not _metrics_to_save.get("thinking"):
                                    _metrics_to_save["thinking"] = thinking_response.strip()
                                _saved_id = save_assistant_response(
                                    sess, session_manager, session, _response_to_save, _metrics_to_save,
                                    character_name=ctx.preset.character_name,
                                    web_sources=web_sources,
                                    rag_sources=ctx.rag_sources,
                                    used_memories=ctx.used_memories,
                                    incognito=incognito,
                                )
                                if _saved_id and checkpoint:
                                    await checkpoint.update()
                                if _saved_id:
                                    yield f'data: {json.dumps({"type": "message_saved", "id": _saved_id})}\n\n'
                                run_post_response_tasks(
                                    sess, session_manager, session, message, _response_to_save,
                                    _metrics_to_save, ctx.uprefs, memory_manager, memory_vector, webhook_manager,
                                    incognito=incognito, compare_mode=compare_mode,
                                    character_name=ctx.preset.character_name,
                                    agent_rounds=_agent_rounds,
                                    agent_tool_calls=_agent_tool_calls,
                                    skills_manager=skills_manager,
                                    owner=_user,
                                    extract_skills=user_requested_agent,
                                    allow_background_extraction=not plan_mode and not tool_policy.block_all_tool_calls,
                                )
                            _stream_set(session, status="done")
                            yield chunk
                except (asyncio.CancelledError, GeneratorExit):
                    # Client disconnected — save partial response via the
                    # shared helper (never raises, so the original
                    # CancelledError propagates cleanly and the outer
                    # finally still pops _active_streams).
                    if full_response:
                        logger.info("Client disconnected mid-stream for session %s, saving partial response (%d chars)", session, len(full_response))
                    _save_partial_response(
                        sess, session_manager, full_response,
                        model=_actual_model or _answered_by or _requested_model,
                        requested_model=_requested_model,
                        incognito=incognito,
                    )
                    raise
                finally:
                    _active_streams.pop(session, None)

        async def _safe_stream() -> AsyncGenerator[str, None]:
            """Wrapper that guarantees _active_streams cleanup even if stream_with_save
            raises before reaching a mode-specific finally block."""
            try:
                async for chunk in stream_with_save():
                    yield chunk
            finally:
                _active_streams.pop(session, None)

        # Compare panes are short-lived, single-shot generations whose sessions
        # exist only to drive that one pane — there's nothing to "resume" and
        # the user expects the pane's Stop button (which aborts the fetch,
        # closing this SSE) to promptly cancel the upstream LLM call. Detaching
        # them would keep burning upstream tokens/compute after the pane is
        # stopped or the comparison is abandoned, and would surface a stale
        # "still streaming" /resume target for a session nobody will revisit.
        #
        # So: stream them directly (no agent_runs wrapping). Starlette cancels
        # the underlying async generator (raising CancelledError/GeneratorExit
        # inside it) as soon as it notices the client disconnected — which the
        # mode-specific except blocks above already handle by saving the
        # partial response exactly once. This stops the upstream call promptly
        # without waiting on the next streamed chunk.
        #
        # Normal chat/agent streams keep the DETACHED behavior below: they
        # survive the client closing the tab / navigating away. The SSE response just subscribes (replay
        # buffered output + live); dropping the SSE only removes a subscriber —
        # the run keeps going and saves the assistant message on completion
        # regardless. Reconnect via /api/chat/resume.
        if compare_mode:
            return StreamingResponse(_safe_stream(), media_type="text/event-stream")

        agent_runs.start(session, _safe_stream())
        return StreamingResponse(agent_runs.subscribe(session), media_type="text/event-stream")

    # ------------------------------------------------------------------ #
    # GET /api/chat/resume — reconnect to a detached run that's still going
    # (e.g. after reopening a session whose agent kept running in the background)
    # ------------------------------------------------------------------ #
    @router.get("/api/chat/resume/{session_id}")
    async def chat_resume(request: Request, session_id: str) -> StreamingResponse:
        _verify_session_owner(request, session_id, session_manager)
        if not _run_is_active(session_id):
            raise HTTPException(404, "No active run for this session")
        return StreamingResponse(agent_runs.subscribe(session_id), media_type="text/event-stream")

    # ------------------------------------------------------------------ #
    # POST /api/chat/stop — cancel a detached run (Stop button). Closing the SSE
    # no longer stops it (it's detached), so the Stop button must call this.
    # ------------------------------------------------------------------ #
    @router.post("/api/chat/stop/{session_id}")
    async def chat_stop(request: Request, session_id: str) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        return {"stopped": _run_stop(session_id)}

    # ------------------------------------------------------------------ #
    # Subagents — session-scoped snapshots and controls for the Agents panel
    # ------------------------------------------------------------------ #
    def _session_is_incognito(session_id: str) -> bool:
        try:
            sess = session_manager.get_session(session_id)
        except Exception:
            return False
        return bool(getattr(sess, "incognito", False))

    def _agent_manager(session_id: str):
        from src import subagents
        manager = subagents.get_manager(session_id)
        if manager is None:
            # Restore persisted terminal records after a restart so the
            # Agents panel is not empty until the next spawn. Incognito
            # sessions must never be persisted.
            manager = subagents.get_or_create_manager(
                session_id, persist=not _session_is_incognito(session_id),
            )
        return manager

    def _require_subagent_privileges(request: Request) -> str:
        from src.settings import is_feature_enabled
        if not is_feature_enabled("subagents", False):
            raise HTTPException(403, "Subagents are disabled by the administrator.")
        owner = effective_user(request)
        auth = getattr(request.app.state, "auth_manager", None)
        privs = auth.get_privileges(owner) if auth and owner else {}
        if not privs.get("can_use_agent", True) or not privs.get("can_use_bash", True):
            raise HTTPException(403, "Subagents need Agent mode and workspace read access.")
        return owner

    @router.get("/api/chat/{session_id}/agents")
    async def list_agents(request: Request, session_id: str, compact: bool = False) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        manager = _agent_manager(session_id)
        if manager is None:
            return {"agents": [], "overview": {"total": 0, "running": 0, "completed": 0, "failed": 0}}
        if compact:
            # Chat polls only display fields. Keep logs, instructions and file contents out.
            from src.subagents.state import RECEIPT_FIELDS
            return {"agents": [
                {field: getattr(record, field) for field in RECEIPT_FIELDS}
                for record in reversed(manager.records.values())
            ]}
        return {"agents": manager.list(), "overview": manager.overview()}

    @router.get("/api/chat/{session_id}/agents/health")
    async def agents_health(request: Request, session_id: str) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        manager = _agent_manager(session_id)
        if manager is None:
            return {"overview": {"total": 0}, "persist": False, "closed": False, "tasks": 0}
        return {
            "overview": manager.overview(),
            "persist": manager.persist,
            "closed": manager.closed,
            "tasks": len(manager.tasks),
        }

    @router.get("/api/subagents/profiles")
    @router.get("/api/chat/{session_id}/agents/profiles")
    async def list_agent_profiles(request: Request, session_id: str = "") -> Dict[str, Any]:
        if session_id:
            _verify_session_owner(request, session_id, session_manager)
        else:
            _require_subagent_privileges(request)
        from src.subagents import list_profiles
        from src.settings import get_setting
        return {
            "profiles": list_profiles(),
            "sandbox_enabled": bool(get_setting("subagents_sandbox_enabled", True)),
        }

    @router.get("/api/chat/{session_id}/agents/{agent_id}")
    async def get_agent(request: Request, session_id: str, agent_id: str) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        manager = _agent_manager(session_id)
        snapshot = manager.get(agent_id) if manager else None
        if snapshot is None:
            raise HTTPException(404, "Agent not found")
        return snapshot

    @router.post("/api/chat/{session_id}/agents/{agent_id}/cancel")
    async def cancel_agent(request: Request, session_id: str, agent_id: str) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        manager = _agent_manager(session_id)
        snapshot = await manager.cancel(agent_id) if manager else None
        if snapshot is None:
            raise HTTPException(404, "Agent not found")
        return snapshot

    @router.post("/api/chat/{session_id}/agents/{agent_id}/pause")
    async def pause_agent(request: Request, session_id: str, agent_id: str) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        manager = _agent_manager(session_id)
        snapshot = manager.pause(agent_id) if manager else None
        if snapshot is None:
            raise HTTPException(404, "Agent not found")
        return snapshot

    @router.post("/api/chat/{session_id}/agents/{agent_id}/resume")
    async def resume_agent(request: Request, session_id: str, agent_id: str) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        manager = _agent_manager(session_id)
        snapshot = manager.resume(agent_id) if manager else None
        if snapshot is None:
            raise HTTPException(404, "Agent not found")
        return snapshot

    @router.post("/api/chat/{session_id}/agents/{agent_id}/approve")
    async def approve_agent(request: Request, session_id: str, agent_id: str) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        manager = _agent_manager(session_id)
        snapshot = manager.approve(agent_id) if manager else None
        if snapshot is None:
            raise HTTPException(404, "Agent not found")
        return snapshot

    @router.post("/api/chat/{session_id}/agents/{agent_id}/reject_approval")
    async def reject_agent_approval(request: Request, session_id: str, agent_id: str) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        manager = _agent_manager(session_id)
        snapshot = manager.reject_approval(agent_id) if manager else None
        if snapshot is None:
            raise HTTPException(404, "Agent not found")
        return snapshot

    @router.get("/api/chat/{session_id}/agents/{agent_id}/artifacts")
    async def agent_artifacts(request: Request, session_id: str, agent_id: str) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        manager = _agent_manager(session_id)
        record = manager.records.get(agent_id) if manager else None
        if record is None:
            raise HTTPException(404, "Agent not found")
        return {
            "agent_id": agent_id,
            "integration_status": record.integration_status,
            "artifacts": record.artifacts,
            "files_modified": list(record.files_modified),
            "claimed_files": list(record.claimed_files),
        }

    @router.get("/api/chat/{session_id}/agents/{agent_id}/diff")
    async def agent_diff(request: Request, session_id: str, agent_id: str) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        manager = _agent_manager(session_id)
        record = manager.records.get(agent_id) if manager else None
        if record is None:
            raise HTTPException(404, "Agent not found")
        project = record.project_workspace
        if not record.staging_workspace or not project:
            return {"files": [], "integration_status": record.integration_status}
        import difflib
        files = []
        from src.subagents.sandbox.artifacts import _inside
        paths = list(record.artifacts.get("files") or [])
        paths.extend(record.artifacts.get("conflicts") or [])
        for relative in dict.fromkeys(paths):
            staged = os.path.join(record.staging_workspace, relative)
            target = os.path.join(project, relative)
            if not _inside(project, target) or not _inside(record.staging_workspace, staged):
                continue
            try:
                old = (
                    open(target, "r", encoding="utf-8", errors="replace").read().splitlines()
                    if os.path.exists(target) else []
                )
                new = open(staged, "r", encoding="utf-8", errors="replace").read().splitlines()
            except OSError:
                continue
            diff = list(difflib.unified_diff(
                old, new, fromfile=f"a/{relative}", tofile=f"b/{relative}", lineterm="",
            ))
            files.append({
                "path": relative,
                "diff": "\n".join(diff[:400]),
                "truncated": len(diff) > 400,
            })
        return {"files": files, "integration_status": record.integration_status}

    @router.post("/api/chat/{session_id}/agents/{agent_id}/integrate")
    async def integrate_agent(request: Request, session_id: str, agent_id: str) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        _require_subagent_privileges(request)
        manager = _agent_manager(session_id)
        if manager is None:
            raise HTTPException(404, "Agent not found")
        from src.subagents import SubagentError
        try:
            snapshot = manager.integrate(agent_id)
        except SubagentError as exc:
            raise HTTPException(400, str(exc))
        if snapshot is None:
            raise HTTPException(404, "Agent not found")
        return snapshot

    @router.post("/api/chat/{session_id}/agents/{agent_id}/reject")
    async def reject_agent(request: Request, session_id: str, agent_id: str) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        manager = _agent_manager(session_id)
        from src.subagents import SubagentError
        try:
            snapshot = manager.reject(agent_id) if manager else None
        except SubagentError as exc:
            raise HTTPException(400, str(exc))
        if snapshot is None:
            raise HTTPException(404, "Agent not found")
        return snapshot

    @router.post("/api/chat/{session_id}/agents/{agent_id}/retry")
    async def retry_agent(request: Request, session_id: str, agent_id: str) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        _require_subagent_privileges(request)
        manager = _agent_manager(session_id)
        if manager is None:
            raise HTTPException(404, "Agent not found")
        from src.subagents import SubagentError
        try:
            options = await _execution_options(request)
            snapshot = await manager.retry(agent_id, _agent_parent(request, session_id, options))
        except SubagentError as exc:
            raise HTTPException(400, str(exc))
        if snapshot is None:
            raise HTTPException(404, "Agent not found")
        return snapshot

    @router.post("/api/chat/{session_id}/agents/{agent_id}/message")
    async def message_agent(request: Request, session_id: str, agent_id: str) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        manager = _agent_manager(session_id)
        if manager is None:
            raise HTTPException(404, "Agent not found")
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(400, "Invalid JSON body")
        instruction = str((body or {}).get("instruction") or "").strip()
        if not instruction:
            raise HTTPException(400, "instruction is required")
        snapshot = await manager.send_instruction(agent_id, instruction)
        if snapshot is None:
            raise HTTPException(404, "Agent not found")
        return snapshot

    @router.post("/api/chat/{session_id}/agents/spawn")
    async def spawn_agent(request: Request, session_id: str) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        from src import subagents
        from src.subagents.tools import _specs_from_payload

        _require_subagent_privileges(request)
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(400, "Invalid JSON body")
        specs = _specs_from_payload(body if isinstance(body, dict) else {})
        if not specs:
            raise HTTPException(400, "Provide at least one agent with a name and task.")
        parent = _agent_parent(request, session_id, body)
        manager = subagents.get_or_create_manager(
            session_id, parent, persist=not parent.incognito,
        )
        try:
            records = await manager.spawn_many(specs, parent)
        except subagents.SubagentError as exc:
            raise HTTPException(400, str(exc))
        return {"agents": [record.snapshot() for record in records]}

    # ------------------------------------------------------------------ #
    # Task plans — propose, edit, approve (spawns agents), reject
    # ------------------------------------------------------------------ #
    async def _execution_options(request: Request) -> dict:
        # Older API clients send an empty POST for approval and retry.
        if not request.headers.get("content-type", "").startswith("application/json"):
            return {}
        try:
            data = await request.json()
        except ValueError:
            raise HTTPException(400, "Invalid JSON body")
        if not isinstance(data, dict):
            raise HTTPException(400, "Expected a JSON object.")
        return data

    def _agent_parent(request: Request, session_id: str, options: dict):
        from src.settings import get_setting
        from src.tool_policy import ToolPolicy
        from src.tool_security import blocked_tools_for_owner
        from src import subagents
        try:
            sess = session_manager.get_session(session_id)
        except (KeyError, SessionNotFoundError):
            raise HTTPException(404, "Session not found")
        owner = effective_user(request)
        # The composer selection can change before any chat message is sent.
        # An explicit clear must never fall back to an older session folder.
        if "workspace" in options:
            raw = options["workspace"]
            if not isinstance(raw, str) or not raw.strip():
                raise HTTPException(400, "Choose a project folder before starting an agent.")
            workspace, rejected = _resolve_request_workspace(request, raw)
            if rejected:
                raise HTTPException(400, "This folder is unavailable or not writable. Choose another folder.")
            if not workspace:
                raise HTTPException(403, "Workspace selection requires administrator access.")
        else:
            workspace, _ = _resolve_request_workspace(request, getattr(sess, "workspace", "") or "")
            if not workspace:
                raise HTTPException(400, "Choose a project folder before starting an agent.")
        if options.get("incognito") is True:
            sess.incognito = True
        _remember_workspace(sess, session_id, workspace)
        return subagents.ParentContext(
            session_id=session_id,
            owner=owner,
            workspace=workspace,
            model=getattr(sess, "model", "") or "",
            endpoint_url=getattr(sess, "endpoint_url", "") or "",
            headers=getattr(sess, "headers", {}) or {},
            tool_policy=ToolPolicy(
                disabled_tools=frozenset(
                    set(get_setting("disabled_tools", []) or [])
                    | blocked_tools_for_owner(owner)
                )
            ),
            incognito=bool(getattr(sess, "incognito", False)),
        )

    @router.get("/api/chat/{session_id}/plans/latest")
    async def latest_plan(request: Request, session_id: str) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        from src.subagents import plans
        plan = plans.latest_plan(session_id, effective_user(request))
        return {"plan": plan.snapshot() if plan else None}

    @router.get("/api/chat/{session_id}/plans/{plan_id}")
    async def get_plan(request: Request, session_id: str, plan_id: str) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        from src.subagents import plans
        plan = plans.get_plan(plan_id)
        if plan is None or plan.session_id != session_id:
            raise HTTPException(404, "Plan not found")
        return plan.snapshot()

    @router.put("/api/chat/{session_id}/plans/{plan_id}")
    async def update_plan(request: Request, session_id: str, plan_id: str) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        from src.subagents import plans
        from src.subagents.tools import _plan_tasks
        from src.subagents.state import SubagentError
        plan = plans.get_plan(plan_id)
        if plan is None or plan.session_id != session_id:
            raise HTTPException(404, "Plan not found")
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(400, "Invalid JSON body")
        try:
            tasks = _plan_tasks((body or {}).get("tasks"))
        except SubagentError as exc:
            raise HTTPException(400, str(exc))
        updated = plans.update_plan(plan_id, tasks, (body or {}).get("title"))
        if updated is None:
            raise HTTPException(400, "Only a proposed plan can be edited.")
        return updated.snapshot()

    @router.post("/api/chat/{session_id}/plans/{plan_id}/approve")
    async def approve_plan(request: Request, session_id: str, plan_id: str) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        _require_subagent_privileges(request)
        from src import subagents
        from src.subagents import plans
        from src.subagents.manager import AgentSpec
        plan = plans.get_plan(plan_id)
        if plan is None or plan.session_id != session_id:
            raise HTTPException(404, "Plan not found")
        if plan.status != "proposed":
            raise HTTPException(400, "Only a proposed plan can be approved.")
        parent = _agent_parent(request, session_id, await _execution_options(request))
        manager = subagents.get_or_create_manager(
            session_id, parent, persist=not parent.incognito,
        )
        specs = [
            AgentSpec(
                id=task.id,
                name=task.title,
                role=task.role,
                task=task.task or task.title,
                depends_on=list(task.depends_on),
                on_failure=task.on_failure,
                read_only=task.read_only,
                max_tokens=task.max_tokens,
                max_seconds=task.max_seconds,
            )
            for task in plan.tasks
        ]
        try:
            records = await manager.spawn_many(specs, parent)
        except subagents.SubagentError as exc:
            raise HTTPException(400, str(exc))
        mapping = {task.id: record.agent_id for task, record in zip(plan.tasks, records)}
        plans.mark_approved(plan_id, mapping)
        return {
            "plan": plans.get_plan(plan_id).snapshot(),
            "agents": [record.snapshot() for record in records],
        }

    @router.post("/api/chat/{session_id}/plans/{plan_id}/reject")
    async def reject_plan(request: Request, session_id: str, plan_id: str) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        from src.subagents import plans
        plan = plans.get_plan(plan_id)
        if plan is None or plan.session_id != session_id:
            raise HTTPException(404, "Plan not found")
        rejected = plans.reject_plan(plan_id)
        if rejected is None:
            raise HTTPException(400, "Only a proposed plan can be rejected.")
        return rejected.snapshot()

    @router.get("/api/chat/{session_id}/agents/{agent_id}/sandbox")
    async def agent_sandbox(request: Request, session_id: str, agent_id: str) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        manager = _agent_manager(session_id)
        record = manager.records.get(agent_id) if manager else None
        if record is None:
            raise HTTPException(404, "Agent not found")
        usage = await manager.sandbox_usage(agent_id) if manager else {"available": False}
        return {
            "agent_id": agent_id,
            "provider": record.sandbox_provider,
            "sandbox_id": record.sandbox_id,
            "status": record.sandbox_status,
            "workspace": record.sandbox_workspace,
            "limits": record.sandbox_limits,
            "network": record.network,
            "usage": usage,
        }

    # ------------------------------------------------------------------ #
    # Cross-session subagent history (owner-scoped)
    # ------------------------------------------------------------------ #
    @router.get("/api/subagents/history")
    async def subagent_history(request: Request) -> Dict[str, Any]:
        from src.subagents import store
        user = effective_user(request)
        data = store.load_all()
        sessions = []
        for session_id, records in data.items():
            if not isinstance(records, list):
                continue
            visible = [
                record for record in records
                if isinstance(record, dict)
                and not record.get("incognito")
                and (user is None or record.get("owner") == user)
            ]
            if not visible:
                continue
            tokens = sum(
                sum((record.get("token_usage") or {}).values())
                for record in visible
            )
            sessions.append({
                "session_id": session_id,
                "agents": len(visible),
                "completed": sum(1 for record in visible if record.get("status") == "completed"),
                "failed": sum(1 for record in visible if record.get("status") == "failed"),
                "tokens": tokens,
                "latest": max((record.get("created_at") or 0) for record in visible),
                "titles": [
                    record.get("task") or record.get("name")
                    for record in visible[:5]
                ],
            })
        sessions.sort(key=lambda item: item["latest"], reverse=True)
        return {"sessions": sessions}

    @router.get("/api/subagents/history/{session_id}")
    async def subagent_history_session(request: Request, session_id: str) -> Dict[str, Any]:
        from src.subagents import store
        user = effective_user(request)
        records = store.load_session(session_id)
        visible = [
            record for record in records
            if isinstance(record, dict)
            and not record.get("incognito")
            and (user is None or record.get("owner") == user)
        ]
        return {"session_id": session_id, "agents": visible}

    # ------------------------------------------------------------------ #
    # Session-scoped background jobs and chat stream status
    # ------------------------------------------------------------------ #
    @router.get("/api/chat/{session_id}/background-jobs")
    def background_jobs(request: Request, session_id: str):
        _verify_session_owner(request, session_id, session_manager)
        from src.tool_security import owner_is_admin_or_single_user
        if not owner_is_admin_or_single_user(get_current_user(request)):
            raise HTTPException(403, "Background jobs require administrator access.")
        from src import bg_jobs
        return [{"id": job["id"], "status": job["status"]}
                for job in bg_jobs.list_for_session(session_id)]

    @router.get("/api/chat/stream_status/{session_id}")
    async def chat_stream_status(request: Request, session_id: str) -> Dict[str, Any]:
        _verify_session_owner(request, session_id, session_manager)
        # Single-registry view: a detached run still going after
        # _active_streams was popped reports as active so the client knows
        # to reconnect via /resume. The .get() inside _run_status_view
        # avoids the KeyError race the old inline version commented on.
        rec = _run_status_view(session_id)
        if rec is None:
            # No active stream is a normal state, not an error. Returning 404
            # made every session open log a console error and look broken.
            return {"status": "idle", "active": False}
        return rec

    # ------------------------------------------------------------------ #
    # POST /api/inject_context
    # ------------------------------------------------------------------ #
    @router.post("/api/inject_context/{session_id}")
    async def inject_context(request: Request, session_id: str, context: str = Form(...)) -> Dict[str, str]:
        _verify_session_owner(request, session_id, session_manager)
        try:
            sess = session_manager.get_session(session_id)
            msg = untrusted_context_message("injected research context", f"Research Context: {context}")
            sess.add_message(ChatMessage(msg["role"], msg["content"], metadata=msg.get("metadata")))
            session_manager.save_sessions()
            return {"status": "context_injected"}
        except (KeyError, SessionNotFoundError):
            raise HTTPException(404, "Session not found")

    # ------------------------------------------------------------------ #
    # GET /api/search — search across chat messages
    # ------------------------------------------------------------------ #
    @router.get("/api/search")
    async def search_messages(
        request: Request,
        q: str = Query("", min_length=0),
        limit: int = Query(20, ge=1, le=100),
    ) -> List[Dict[str, Any]]:
        if not q or not q.strip():
            return []

        _user = effective_user(request)
        return [
            result.to_dict()
            for result in search_session_messages(
                q,
                limit=limit,
                owner=_user,
                restrict_owner=_user is not None,
                include_legacy_owner=False,
            )
        ]

    # ------------------------------------------------------------------ #
    # POST /api/rewrite — lightweight rewrite of last AI message (no tools)
    # ------------------------------------------------------------------ #
    @router.post("/api/rewrite")
    async def rewrite_message(request: Request) -> StreamingResponse:
        """Rewrite the last AI message with an instruction (shorter/simpler/etc).

        Unlike the full chat pipeline, this does NOT run the agent loop or tools.
        It just asks the LLM to rewrite the given text.
        """
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(400, "Invalid JSON")

        session_id = body.get("session_id")
        original_text = body.get("original_text", "")
        instruction = body.get("instruction", "")
        msg_id = body.get("msg_id") or ""

        if not session_id or not original_text or not instruction:
            raise HTTPException(400, "session_id, original_text, and instruction are required")
        # Cap rewrite inputs: the prompt is built by interpolation, so an
        # unbounded original_text/instruction blows the context (or the bill).
        if not isinstance(original_text, str) or not isinstance(instruction, str):
            raise HTTPException(400, "original_text and instruction must be strings")
        if not isinstance(msg_id, str):
            raise HTTPException(400, "msg_id must be a string")
        if len(original_text) > 20000:
            raise HTTPException(400, "original_text is too long (max 20000 characters)")
        if len(instruction) > 2000:
            raise HTTPException(400, "instruction is too long (max 2000 characters)")

        _verify_session_owner(request, session_id, session_manager)

        try:
            sess = session_manager.get_session(session_id)
        except (KeyError, SessionNotFoundError):
            raise HTTPException(404, "Session not found")

        # Same allowed_models + daily-cap gate as the chat paths, so rewrite
        # can't be used to burn tokens on a model the caller may not use.
        _enforce_chat_privileges(request, sess)
        resolve_session_auth(sess, session_id, owner=effective_user(request))

        # Resolve once before streaming. Never substitute the newest message
        # when an older reply (or a continuation bubble) cannot be identified.
        target = None
        target_db_id = None
        for candidate in reversed(sess.history):
            if isinstance(candidate, dict):
                role = candidate.get("role")
                content = candidate.get("content")
                metadata = candidate.get("metadata") or {}
            else:
                role = candidate.role
                content = candidate.content
                metadata = candidate.metadata or {}
            if role != "assistant":
                continue
            candidate_id = metadata.get("_db_id")
            if (msg_id and candidate_id == msg_id) or (not msg_id and content == original_text):
                target = candidate
                target_db_id = candidate_id
                break
        if target is None:
            raise HTTPException(404, "Assistant message not found")

        messages = [
            {"role": "system", "content": (
                "You are rewriting a previous response. Follow the instruction exactly. "
                "Output ONLY the rewritten text — no preamble, no explanation, no meta-commentary. "
                "Preserve any formatting (markdown, code blocks, lists) from the original."
            )},
            {"role": "user", "content": (
                f"Here is the original response:\n\n{original_text}\n\n"
                f"Instruction: {instruction}"
            )},
        ]

        async def stream_rewrite() -> AsyncGenerator[str, None]:
            full_response = ""
            try:
                async for chunk in stream_llm(
                    sess.endpoint_url,
                    sess.model,
                    messages,
                    headers=sess.headers,
                    temperature=0.7,
                    # 0 = let the server decide (no cap). A hardcoded 4096 made
                    # local reasoning models (Qwen3 / R1) burn the whole budget
                    # inside <think> and emit no rewrite — the bubble just hung
                    # on "Rewriting...". Same fix as the chat max_tokens cap.
                    max_tokens=0,
                    tools=None,
                ):
                    if chunk.startswith("data: ") and not chunk.startswith("data: [DONE]"):
                        try:
                            data = json.loads(chunk[6:])
                            if data.get("error"):
                                yield chunk
                                return
                            if "delta" in data:
                                # Forward the chunk (so the client can show a
                                # thinking indicator) but DON'T fold reasoning
                                # tokens into the saved rewrite — only real
                                # content. reasoning_content arrives flagged
                                # with thinking:true.
                                if not data.get("thinking"):
                                    full_response += data["delta"]
                                yield chunk
                        except json.JSONDecodeError:
                            yield chunk
                    elif chunk.startswith("event: "):
                        yield chunk
                        if chunk.startswith("event: error"):
                            return
                    elif chunk == "data: [DONE]\n\n":
                        # Update the last assistant message in session history.
                        # Strip reasoning-model <think> blocks so the persisted
                        # rewrite is just the rewritten text, not its scratchpad.
                        from src.research_utils import strip_thinking
                        full_response = strip_thinking(full_response).strip() or full_response
                        if full_response:
                            if target_db_id:
                                db = SessionLocal()
                                try:
                                    db.query(DBChatMessage).filter(
                                        DBChatMessage.id == target_db_id,
                                        DBChatMessage.session_id == session_id,
                                        DBChatMessage.role == 'assistant',
                                    ).update({"content": full_response})
                                    db.commit()
                                except Exception:
                                    db.rollback()
                                    raise
                                finally:
                                    db.close()
                            # Ephemeral replies have no DB ID and stay in RAM.
                            if isinstance(target, dict):
                                target["content"] = full_response
                            else:
                                target.content = full_response
                            session_manager.save_sessions()
                        yield chunk
            except Exception as e:
                logger.error("Rewrite stream error: %s", e)
                yield f'event: error\ndata: {json.dumps({"error": str(e), "status": 500})}\n\n'

        return StreamingResponse(stream_rewrite(), media_type="text/event-stream")

    return router
