"""Run preparation for the agent loop."""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Dict, Optional

from src.agent.config import AgentRunConfig
from src.agent.events import sse
from src.agent.intent import (
    _classify_agent_request,
    requests_agent_team,
    _detect_admin_intent,
    _insert_before_latest_user,
    _is_casual_low_signal,
    _minimal_zephyrus_doc_messages,
    _minimal_zephyrus_general_messages,
    _minimal_zephyrus_notes_messages,
    _turn_targets_active_document,
    _uploaded_files_context_message,
    _user_turn_count,
)
from src.agent.prompts import PLAN_MODE_DIRECTIVE, build_active_plan_note
from src.agent.text import _extract_last_user_message
from src.agent.tool_selection import is_workspace_coding_task, select_tools
from src.tool_policy import GUIDE_ONLY_DIRECTIVE, known_tool_names

logger = logging.getLogger(__name__)


@dataclass
class PreparedRun:
    direct_low_signal: bool = False
    team_requested: bool = False
    workspace_coding: bool = False
    messages: list = field(default_factory=list)
    last_user: str = ""
    zephyrus_qwen_finetune_model: bool = False
    mcp_mgr: object = None
    prep_timings: Dict[str, float] = field(default_factory=dict)
    disabled_tools: set = field(default_factory=set)
    guide_only: bool = False
    relevant_tools: Optional[set] = None
    needs_admin: bool = False
    is_api_model: bool = False
    mcp_schemas: list = field(default_factory=list)
    zephyrus_doc_finetune_mode: bool = False
    zephyrus_notes_finetune_mode: bool = False
    zephyrus_doc_stream_create_mode: bool = False
    prep_event: str = ""
    plan_mode: bool = False
    approved_plan: Optional[str] = None
    workspace: Optional[str] = None
    session_id: Optional[str] = None
    owner: Optional[str] = None
    tool_policy: object = None
    forced_tools: set = field(default_factory=set)
    uploaded_files: list = field(default_factory=list)
    workload: str = "foreground"
    is_teacher_run: bool = False
    endpoint_url: str = ""
    model: str = ""
    headers: Optional[dict] = None
    temperature: float = 0.3
    max_tokens: int = 4096
    prompt_type: Optional[str] = None
    max_rounds: int = 0
    max_tool_calls: int = 0
    context_length: int = 0
    active_document: object = None
    fallbacks: list = field(default_factory=list)


@dataclass
class PrepareDeps:
    """Callables injected by the facade so tests can monkeypatch them."""

    get_setting: object
    get_mcp_manager: object
    estimate_tokens: object
    blocked_tools_for_owner: object
    apply_plan_restrictions: object
    lookup_endpoint_supports: object
    is_ollama_native_url: object
    is_ollama_openai_compat_url: object
    host_in_api_hosts: object
    build_system_prompt: object
    load_mcp_disabled_map: object


async def prepare_run(config: AgentRunConfig, deps: PrepareDeps) -> PreparedRun:
    endpoint_url = config.endpoint_url
    model = config.model
    messages = config.messages
    headers = config.headers
    temperature = config.temperature
    max_tokens = config.max_tokens
    prompt_type = config.prompt_type
    max_rounds = config.max_rounds
    max_tool_calls = config.max_tool_calls
    context_length = config.context_length
    active_document = config.active_document
    session_id = config.session_id
    disabled_tools = set(config.disabled_tools)
    owner = config.owner
    relevant_tools = (
        set(config.relevant_tools) if config.relevant_tools is not None else None
    )
    fallbacks = list(config.fallbacks)
    plan_mode = config.plan_mode
    approved_plan = config.approved_plan
    tool_policy = config.tool_policy
    workspace = config.workspace
    forced_tools = set(config.forced_tools)
    uploaded_files = list(config.uploaded_files)
    workload = config.workload
    is_teacher_run = config.is_teacher_run
    mcp_mgr = deps.get_mcp_manager()
    prep_timings: Dict[str, float] = {}
    disabled_tools = set(disabled_tools or [])
    if tool_policy:
        disabled_tools.update(tool_policy.all_disabled_names())
        if tool_policy.block_all_tool_calls:
            # Direct callers can construct a policy without enumerating names.
            # Keep the advertised capabilities consistent with execution.
            disabled_tools.update(known_tool_names())
        if tool_policy.disable_mcp or tool_policy.block_all_tool_calls:
            mcp_mgr = None
    guide_only = bool(tool_policy and tool_policy.mode == "guide_only")
    # Subagent orchestration is opt-in. Filter the schemas when the admin has
    # not enabled it so the model is never told about a tool it cannot call.
    try:
        from src.settings import is_feature_enabled as _feature_enabled
        if not _feature_enabled("subagents", False):
            disabled_tools.update({"spawn_agent", "manage_agents", "propose_plan"})
    except Exception:
        logger.debug("subagent feature check skipped", exc_info=True)
    public_blocked_tools = deps.blocked_tools_for_owner(owner)
    if public_blocked_tools:
        disabled_tools.update(public_blocked_tools)
        if "manage_skills" in public_blocked_tools:
            disabled_tools.add("skill")
        # MCP tools are namespaced dynamically, so hide all MCP schemas for
        # public/non-admin users rather than trying to enumerate every tool.
        mcp_mgr = None

    if plan_mode:
        deps.apply_plan_restrictions(disabled_tools)

    uploaded_files = uploaded_files or []
    _upload_msg = _uploaded_files_context_message(uploaded_files)
    if _upload_msg:
        messages = _insert_before_latest_user(messages, _upload_msg)

    _t0 = time.time()
    _needs_admin = _detect_admin_intent(messages)
    _last_user = _extract_last_user_message(messages)
    _zephyrus_qwen_finetune_model = (model or "").lower().startswith("zephyrus-qwen3")
    team_requested = (
        not plan_mode and not guide_only and not approved_plan and not is_teacher_run
        and requests_agent_team(_last_user)
    )
    _intent = _classify_agent_request(messages, _last_user)
    _low_signal_turn = bool(_intent.get("low_signal"))
    _casual_low_signal_turn = _is_casual_low_signal(_last_user)
    _existing_conversation = _user_turn_count(messages) > 1
    _active_document_relevant = _turn_targets_active_document(_intent, _last_user, active_document)
    _prompt_active_document = active_document if _active_document_relevant else None
    _direct_low_signal = (
        _low_signal_turn
        and not team_requested
        and not _existing_conversation
        and not bool(_intent.get("continuation"))
        and not plan_mode
        and not approved_plan
        and not guide_only
        and (_casual_low_signal_turn or not _active_document_relevant)
        and (_casual_low_signal_turn or not workspace)
        and not forced_tools
        and not relevant_tools
    )
    # Tool retrieval uses the latest message by default. It may inherit recent
    # user turns only for explicit continuations ("yes", "do it", "1").
    _retrieval_query = str(_intent.get("retrieval_query") or _last_user)
    logger.info(
        "[agent-intent] latest=%r continuation=%s low_signal=%s domains=%s active_doc_relevant=%s retrieval_query=%r",
        _last_user[:120],
        bool(_intent.get("continuation")),
        _low_signal_turn,
        sorted(_intent.get("domains") or []),
        _active_document_relevant,
        _retrieval_query[:200],
    )
    if _low_signal_turn and _existing_conversation:
        logger.info(
            "[agent] keeping contextual path for low-signal turn in existing conversation latest=%r",
            _last_user[:80],
        )
    _mcp_disabled_map = (
        await asyncio.to_thread(deps.load_mcp_disabled_map) if mcp_mgr else {}
    )

    if mcp_mgr:
        # Apply both server and per-action restrictions to descriptions, schemas
        # and execution, including calls generated without a schema.
        for server, names in _mcp_disabled_map.items():
            disabled_tools.update(f"mcp__{server}__{name}" for name in names)
        if "builtin_browser" in disabled_tools:
            for tool in mcp_mgr.get_all_tools():
                if tool["server_id"] == "builtin_browser":
                    _mcp_disabled_map.setdefault("builtin_browser", set()).add(tool["name"])
                    disabled_tools.add(tool["qualified_name"])

    if _direct_low_signal:
        return PreparedRun(
            direct_low_signal=True,
            messages=messages,
            last_user=_last_user,
            zephyrus_qwen_finetune_model=_zephyrus_qwen_finetune_model,
            endpoint_url=endpoint_url,
            model=model,
            headers=headers,
            temperature=temperature,
            max_tokens=max_tokens,
            session_id=session_id,
            workload=workload,
            fallbacks=fallbacks,
        )

    if plan_mode and mcp_mgr:
        # Allow read-only MCP tools to investigate, block write/unknown ones:
        # hide them from the schemas AND reject them at runtime by qualified name.
        _mcp_block_map, _mcp_block_q = mcp_mgr.plan_mode_blocked_mcp()
        for _sid, _names in _mcp_block_map.items():
            _mcp_disabled_map.setdefault(_sid, set()).update(_names)
        disabled_tools.update(_mcp_block_q)
    prep_timings["request_setup"] = time.time() - _t0

    # Tool selection: RAG, keyword fallback, domain seeding, workspace and
    # document unions, forced tools, and skill-toolset unlocking.
    _t1 = time.time()
    workspace_coding = bool(
        workspace and not guide_only and not team_requested and not plan_mode
        and not uploaded_files and not active_document and is_workspace_coding_task(_last_user)
    )
    # Short, explicit requests such as "fix a.py and run pytest" can be
    # classified as low signal. Preserve their tool policy and enable recovery.
    if workspace_coding and not _low_signal_turn and relevant_tools is None:
        # select_tools still adds workspace, forced and skill tools. Avoid a
        # vector lookup and broad substring matches for unambiguous code work.
        relevant_tools = {"ask_user", "update_plan", "propose_plan"}
        _intent = {**_intent, "domains": {"files"}}
        _needs_admin = False
    _selection = await select_tools(
        intent=_intent,
        low_signal_turn=_low_signal_turn,
        retrieval_query=_retrieval_query,
        workspace=workspace,
        guide_only=guide_only,
        uploaded_files=uploaded_files,
        forced_tools=forced_tools,
        disabled_tools=disabled_tools,
        mcp_mgr=mcp_mgr,
        mcp_disabled_map=_mcp_disabled_map,
        owner=owner,
        active_document_relevant=_active_document_relevant,
        prompt_active_document=_prompt_active_document,
        zephyrus_qwen_finetune_model=_zephyrus_qwen_finetune_model,
        last_user=_last_user,
        relevant_tools=relevant_tools,
    )
    _relevant_tools = _selection.relevant_tools
    if team_requested and _relevant_tools is not None:
        _relevant_tools.update({"spawn_agent", "manage_agents"} - disabled_tools)
    _skill_selection = _selection.skill_selection
    _zephyrus_doc_finetune_mode = _selection.zephyrus_doc_finetune_mode
    _zephyrus_notes_finetune_mode = _selection.zephyrus_notes_finetune_mode
    _zephyrus_doc_stream_create_mode = _selection.zephyrus_doc_stream_create_mode
    prep_timings["tool_selection"] = time.time() - _t1

    _t2 = time.time()
    # Hosted-API match by URL, OR the model name looks like a recent model
    # known to follow OpenAI-style function calling (DeepSeek, GPT*, Claude,
    # Gemini, Qwen3+, Mixtral, Llama 3.1+). Caught the DeepSeek-via-local-
    # vLLM case where endpoint_url doesn't include a vendor host.
    _model_lc = (model or "").lower()
    # Step 1: per-endpoint override (set at registration time from the
    # serve command — `--enable-auto-tool-choice` flips it on. UI can
    # also toggle per endpoint). NULL = unknown; for local Ollama /v1 we
    # default to fenced tools, otherwise fall through to keyword + host checks.
    _endpoint_supports: Optional[bool] = None
    try:
        _endpoint_supports = await asyncio.to_thread(
            deps.lookup_endpoint_supports, endpoint_url
        )
    except Exception as _e:
        logger.debug(f"endpoint supports_tools lookup failed: {_e}")
    _model_supports_tools = any(kw in _model_lc for kw in (
        "gpt-4", "gpt-5", "gpt-o", "claude", "gemini", "gemma",
        "qwen3", "qwen2.5", "mixtral", "mistral", "llama-3.1", "llama-3.2",
        "llama-3.3", "llama-4", "llama3.1", "llama3.2", "llama3.3", "llama4",
        # Local-served models that follow OpenAI-style function calling
        # via vLLM's `--enable-auto-tool-choice`. Belt-and-suspenders
        # with the per-endpoint flag above.
        "minimax", "kimi", "yi-", "phi-3", "phi-4", "command-r",
        "glm-4", "internlm", "hermes",
        # deepseek-v2/v3/chat support tools via the cloud API; deepseek-r1
        # (reasoning model) does not — handled by the blocklist below.
        "deepseek-v", "deepseek-chat",
    ))
    # Models known to reject tool schemas at the Ollama/local level even when
    # the endpoint URL would otherwise enable native function calling.
    # The per-endpoint supports_tools flag (True/False) always takes priority
    # and can override this list for users who know their setup.
    _model_no_tools = any(kw in _model_lc for kw in (
        "deepseek-r1",
        # Open-weight GPT-OSS models are commonly served through llama.cpp /
        # llama-cpp-python. Their names contain "gpt-o", but they do not use
        # OpenAI's native tool-call channel unless the endpoint opts in.
        "gpt-oss",
    ))
    # Native Ollama endpoints (/api/chat) handle tool schemas differently from
    # the OpenAI-compat path. Models like gemma4, qwen3.5, ministral respond to
    # tool schemas by emitting a single native tool_call token then stopping,
    # rather than writing a fenced block — the agent loop sees 1 token and no
    # recognised tool, so the round terminates immediately (issue #1567).
    # Unless the endpoint is explicitly marked supports_tools=True by the user
    # (via the endpoint settings toggle), treat Ollama-native as text-only so
    # the fenced-block path is used instead of native function calling.
    _is_ollama_native = deps.is_ollama_native_url(endpoint_url or "")
    _ollama_openai_compat = deps.is_ollama_openai_compat_url(endpoint_url or "")
    if _endpoint_supports is True:
        _is_api_model = True
    elif (
        _endpoint_supports is False
        or _model_no_tools
        or _is_ollama_native
        or _ollama_openai_compat
    ):
        _is_api_model = False
    else:
        _is_api_model = deps.host_in_api_hosts(endpoint_url) or _model_supports_tools
        if not _is_api_model and not (tool_policy and tool_policy.block_all_tool_calls):
            # Unknown third-party model/endpoint: probe once (cached on disk)
            # instead of guessing from the model name. A provider that accepts
            # an OpenAI `tools` array and returns `tool_calls` gets native
            # function calling; one that rejects/ignores it keeps the
            # text-fenced path. None (network/auth failure) falls back to the
            # existing heuristic.
            try:
                from src.model_capabilities import detect_native_tool_support
                _probed = await detect_native_tool_support(endpoint_url, model, headers)
                if _probed is not None:
                    _is_api_model = _probed
            except Exception as _probe_err:
                logger.debug(f"tool-capability probe skipped: {_probe_err}")
    _compact_agent_prompt = guide_only or _is_api_model or _is_ollama_native or _ollama_openai_compat
    messages, mcp_schemas = deps.build_system_prompt(
        messages, model, _prompt_active_document, mcp_mgr, disabled_tools,
        needs_admin=_needs_admin, relevant_tools=_relevant_tools,
        mcp_disabled_map=_mcp_disabled_map,
        compact=_compact_agent_prompt,
        owner=owner,
        suppress_local_context=guide_only,
        suppress_skills=_low_signal_turn,
        workspace=workspace,
        skill_suggestions=_skill_selection,
    )
    if _zephyrus_doc_finetune_mode and not plan_mode and not approved_plan and not guide_only:
        messages = _minimal_zephyrus_doc_messages(
            messages,
            _prompt_active_document,
            stream_create=_zephyrus_doc_stream_create_mode,
        )
        mcp_schemas = []
        logger.info(
            "[agent-intent] zephyrus doc minimal prompt active active_doc=%s stream_create=%s messages=%s",
            bool(_prompt_active_document),
            _zephyrus_doc_stream_create_mode,
            len(messages),
        )
    elif _zephyrus_notes_finetune_mode and not plan_mode and not approved_plan and not guide_only:
        messages = _minimal_zephyrus_notes_messages(messages)
        mcp_schemas = []
        logger.info(
            "[agent-intent] zephyrus notes minimal prompt active messages=%s",
            len(messages),
        )
    elif _zephyrus_qwen_finetune_model and not plan_mode and not approved_plan and not guide_only:
        messages = _minimal_zephyrus_general_messages(
            messages,
            include_memory=True,
        )
        mcp_schemas = []
        logger.info(
            "[agent-intent] zephyrus general minimal prompt active messages=%s",
            len(messages),
        )
    if plan_mode and not guide_only:
        # Lead with the planning directive so the model describes the proposed
        # change. The read-only tool policy enforces the restriction separately.
        if messages and messages[0].get("role") == "system":
            messages[0]["content"] = PLAN_MODE_DIRECTIVE + "\n\n" + (messages[0].get("content") or "")
        else:
            messages.insert(0, {"role": "system", "content": PLAN_MODE_DIRECTIVE})
    elif approved_plan and approved_plan.strip() and not guide_only:
        # EXECUTING an approved plan. Pin the checklist as a top-of-context
        # system note so a long plan on a weak model survives history
        # truncation — the agent can always re-read the plan instead of losing
        # the thread. (The first system message is kept by the context trimmer.)
        _plan_note = build_active_plan_note(approved_plan)
        if messages and messages[0].get("role") == "system":
            messages[0]["content"] = _plan_note + "\n\n" + (messages[0].get("content") or "")
        else:
            messages.insert(0, {"role": "system", "content": _plan_note})
        logger.info("[plan] pinned approved plan (%d chars) for execution turn", len(approved_plan))
    if guide_only:
        if messages and messages[0].get("role") == "system":
            messages[0]["content"] = GUIDE_ONLY_DIRECTIVE + "\n\n" + (messages[0].get("content") or "")
        else:
            messages.insert(0, {"role": "system", "content": GUIDE_ONLY_DIRECTIVE})
    prep_timings["prompt_build"] = time.time() - _t2

    _t3 = time.time()
    try:
        from src.context_compactor import trim_for_context
        from src.context_budget import compute_input_token_budget, DEFAULT_HARD_MAX, DEFAULT_BUDGET, budget_is_explicit as _budget_is_explicit
        from src.model_context import budget_context_for_model

        soft_budget = int(deps.get_setting("agent_input_token_budget", DEFAULT_BUDGET) or 0)
        if soft_budget > 0:
            before_trim_tokens = deps.estimate_tokens(messages)
            reserve_tokens = min(max(max_tokens or 1024, 512), 2048)
            # Ceiling for the auto-derived budget (no effect on an explicit budget;
            # see #1230). Falls back to DEFAULT_HARD_MAX on missing/malformed values
            # so misconfig can't zero the budget.
            try:
                hard_max = int(deps.get_setting("agent_input_token_hard_max", DEFAULT_HARD_MAX) or DEFAULT_HARD_MAX)
            except (TypeError, ValueError):
                hard_max = DEFAULT_HARD_MAX
            if hard_max <= 0:
                hard_max = DEFAULT_HARD_MAX
            # Default value = auto sentinel (scale to the window); any other value =
            # explicit cap. Value-based, not presence-based, because the save path
            # materializes defaults so a persisted default must still read as auto (#4121).
            budget_is_explicit = _budget_is_explicit(soft_budget)
            # Scale only off a window we actually discovered, bound to the value it
            # proves (else 0) — not the passed-in context_length, which can be stale
            # or unset for some callers (#4122 review).
            try:
                ctx_for_budget = await asyncio.wait_for(
                    asyncio.to_thread(budget_context_for_model, endpoint_url, model, fallback=context_length),
                    timeout=2.0,
                )
            except asyncio.TimeoutError:
                logger.debug("Context discovery timed out, using conservative budget")
                ctx_for_budget = 0
            effective_budget = compute_input_token_budget(
                soft_budget,
                ctx_for_budget,
                budget_is_explicit,
                hard_max=hard_max,
            )
            trimmed_messages = trim_for_context(
                messages,
                effective_budget,
                reserve_tokens=reserve_tokens,
            )
            after_trim_tokens = deps.estimate_tokens(trimmed_messages)
            if after_trim_tokens < before_trim_tokens:
                logger.info(
                    "[agent] soft-trimmed context: %s -> %s tokens (budget=%s, reserve=%s)",
                    before_trim_tokens,
                    after_trim_tokens,
                    effective_budget,
                    reserve_tokens,
                )
                messages = trimmed_messages
    except Exception as e:
        logger.warning("[agent] Soft context trim skipped: %s", e)
    prep_timings["context_trim"] = time.time() - _t3

    # Strip internal metadata keys before sending to the LLM API
    messages = [{k: v for k, v in msg.items() if k != "_protected"} for msg in messages]

    agent_prompt_tokens = deps.estimate_tokens(messages)
    logger.info(
        "[agent-timing] prep_done model=%s prompt_tokens=%s context_length=%s prep=%s",
        model,
        agent_prompt_tokens,
        context_length,
        {k: round(v, 3) for k, v in prep_timings.items()},
    )
    prep_event = sse({'type': 'agent_prep', 'team_requested': team_requested and 'spawn_agent' not in disabled_tools, 'data': {k: round(v, 3) for k, v in prep_timings.items()}})

    return PreparedRun(
        direct_low_signal=False,
        team_requested=team_requested,
        workspace_coding=workspace_coding,
        messages=messages,
        last_user=_last_user,
        zephyrus_qwen_finetune_model=_zephyrus_qwen_finetune_model,
        mcp_mgr=mcp_mgr,
        prep_timings=prep_timings,
        disabled_tools=disabled_tools,
        guide_only=guide_only,
        relevant_tools=_relevant_tools,
        needs_admin=_needs_admin,
        is_api_model=_is_api_model,
        mcp_schemas=mcp_schemas,
        zephyrus_doc_finetune_mode=_zephyrus_doc_finetune_mode,
        zephyrus_notes_finetune_mode=_zephyrus_notes_finetune_mode,
        zephyrus_doc_stream_create_mode=_zephyrus_doc_stream_create_mode,
        prep_event=prep_event,
        plan_mode=plan_mode,
        approved_plan=approved_plan,
        workspace=workspace,
        session_id=session_id,
        owner=owner,
        tool_policy=tool_policy,
        forced_tools=forced_tools,
        uploaded_files=uploaded_files,
        workload=workload,
        is_teacher_run=is_teacher_run,
        endpoint_url=endpoint_url,
        model=model,
        headers=headers,
        temperature=temperature,
        max_tokens=max_tokens,
        prompt_type=prompt_type,
        max_rounds=max_rounds,
        max_tool_calls=max_tool_calls,
        context_length=context_length,
        active_document=active_document,
        fallbacks=fallbacks,
    )
