"""Tool selection for the agent loop.

RAG retrieval, keyword fallback, domain seeding, workspace/document unions,
forced tools, and skill-toolset unlocking live here so the loop stays
orchestration-only.
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Optional

from src.action_intents import is_site_search
from src.agent.intent import _looks_like_notes_turn
from src.agent.prompts import _DOMAIN_TOOL_MAP, _with_workspace_file_tools
from src.tool_policy import WEB_TOOL_NAMES
from src.tool_security import PLAN_MODE_MARKER

logger = logging.getLogger(__name__)

_TOOL_SELECTION_TIMEOUT_SECONDS = 1.5

_BROWSER_REQUEST = re.compile(
    r"\b(?:browser|browse|navigate to|visit|take a screenshot)\b|"
    r"\b(?:go to|open)\s+[^\n]{0,80}?(?:https?://|www\.|\b(?:wikipedia|website|site|page)\b|\.(?:com|org|net|io|edu|gov)\b)",
    re.I,
)
_BROWSER_ACTIONS = {
    "browser_navigate", "browser_snapshot", "browser_click", "browser_type",
    "browser_press_key", "browser_wait_for", "browser_take_screenshot",
    "browser_tabs", "browser_navigate_back", "browser_close",
}


# Keep general retrieval for mixed workflows. "lease token", "document
# the design" and "server.py" alone should not load admin and office schemas.
_CODE_TASK = re.compile(
    r"\b(?:pytest|unittest|npm|tsc|cargo|refactor|codebase|unit tests?|"
    r"integration tests?|stack trace|pull request|source code)\b|"
    r"\w+\.(?:py|tsx?|jsx?|rs|go|cpp|java|cs|rb|php|vue|svelte)\b", re.I,
)
_EXTERNAL_TASK = re.compile(
    r"\b(?:browser|screenshot|mcp|web search|search the web|look up|research|"
    r"calendar|email|spreadsheet|presentation|pdf|zephyrus settings|admin|"
    r"my (?:notes|documents|tasks|sessions)|(?:switch|download|serve) (?:a |the )?model|"
    r"webhook|deploy|github|jira|slack|subagents?)\b|https?://", re.I,
)


def is_workspace_coding_task(text: str) -> bool:
    return bool(_CODE_TASK.search(text) and not _EXTERNAL_TASK.search(text))


@dataclass
class ToolSelection:
    relevant_tools: Optional[set]
    skill_selection: Optional[list]
    zephyrus_doc_finetune_mode: bool
    zephyrus_notes_finetune_mode: bool
    zephyrus_doc_stream_create_mode: bool


async def select_tools(
    *,
    intent: dict,
    low_signal_turn: bool,
    retrieval_query: str,
    workspace: Optional[str],
    guide_only: bool,
    uploaded_files: list,
    forced_tools: Optional[set],
    disabled_tools: set,
    mcp_mgr,
    mcp_disabled_map: dict,
    owner: Optional[str],
    active_document_relevant: bool,
    prompt_active_document,
    zephyrus_qwen_finetune_model: bool,
    last_user: str,
    relevant_tools: Optional[set],
) -> ToolSelection:
    # RAG-based tool selection: retrieve relevant tools for this query.
    # If caller provided a pre-computed set (e.g. task_scheduler), use that.
    # Copy: the loop mutates the selection (domain seeding, workspace union,
    # skill unlocks). Mutating the caller's set is a shared-state bug.
    relevant_tools = set(relevant_tools) if relevant_tools is not None else None
    skill_selection = None
    if relevant_tools:
        logger.info(f"[tool-rag] Using caller-provided relevant_tools ({len(relevant_tools)} tools)")
    if not guide_only and not relevant_tools and low_signal_turn:
        from src.tool_index import ALWAYS_AVAILABLE
        if workspace:
            # An active workspace IS the file-work signal: a vague "look at the
            # project" means explore this folder. Surface only the READ-ONLY file
            # tools (intersection with the plan-mode read-only allowlist) so the
            # agent can investigate; write/shell tools stay out until the request
            # actually calls for them (RAG retrieval adds those on a real ask).
            relevant_tools = set(ALWAYS_AVAILABLE)
            from src.tool_security import PLAN_MODE_READONLY_TOOLS
            relevant_tools |= (_DOMAIN_TOOL_MAP["files"] & PLAN_MODE_READONLY_TOOLS)
            logger.info("[tool-rag] Low-signal but workspace active; including read-only file tools")
        else:
            # Don't short-circuit: fall through to RAG retrieval below.
            # Non-English queries are flagged low_signal by the English-only
            # intent classifier, but fastembed retrieval works across languages.
            logger.info("[tool-rag] Low-signal query; will run RAG retrieval")
    if not guide_only and not relevant_tools:
        try:
            from src.tool_index import get_tool_index, ALWAYS_AVAILABLE
            try:
                tool_idx = await asyncio.wait_for(
                    asyncio.to_thread(get_tool_index),
                    timeout=_TOOL_SELECTION_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "[tool-rag] Tool index init exceeded %.1fs; falling back to always-available tools",
                    _TOOL_SELECTION_TIMEOUT_SECONDS,
                )
                tool_idx = None
                relevant_tools = set(ALWAYS_AVAILABLE)
            if tool_idx:
                if mcp_mgr:
                    try:
                        await asyncio.wait_for(
                            asyncio.to_thread(tool_idx.index_mcp_tools, mcp_mgr, mcp_disabled_map),
                            timeout=_TOOL_SELECTION_TIMEOUT_SECONDS,
                        )
                    except asyncio.TimeoutError:
                        logger.warning(
                            "[tool-rag] MCP tool indexing exceeded %.1fs; continuing without reindex",
                            _TOOL_SELECTION_TIMEOUT_SECONDS,
                        )
                if retrieval_query:
                    try:
                        relevant_tools = await asyncio.wait_for(
                            asyncio.to_thread(tool_idx.get_tools_for_query, retrieval_query, 8),
                            timeout=_TOOL_SELECTION_TIMEOUT_SECONDS,
                        )
                        logger.info(f"[tool-rag] Retrieved tools for query: {sorted(relevant_tools - ALWAYS_AVAILABLE)}")
                    except asyncio.TimeoutError:
                        logger.warning(
                            "[tool-rag] Retrieval exceeded %.1fs; falling back to keyword tool selection",
                            _TOOL_SELECTION_TIMEOUT_SECONDS,
                        )
                        relevant_tools = None
        except Exception as e:
            logger.warning(f"[tool-rag] Retrieval failed, using keyword fallback: {e}")
            relevant_tools = None

    # Fallback: if RAG unavailable, use keyword-based tool selection
    # instead of sending ALL tools (which overwhelms the model).
    if not guide_only and not relevant_tools and retrieval_query:
        from src.tool_index import ALWAYS_AVAILABLE, ToolIndex
        relevant_tools = set(ALWAYS_AVAILABLE)
        ql = retrieval_query.lower()
        for keywords, tools in ToolIndex._KEYWORD_HINTS.items():
            if any(kw in ql for kw in keywords):
                relevant_tools.update(tools)
        logger.info(f"[tool-rag] Keyword fallback selected: {sorted(relevant_tools - ALWAYS_AVAILABLE)}")

    if not guide_only and relevant_tools is not None:
        for _domain in (intent.get("domains") or set()):
            relevant_tools.update(_DOMAIN_TOOL_MAP.get(str(_domain), set()))
        if "cookbook" in (intent.get("domains") or set()):
            relevant_tools.update({
                "list_served_models",
                "list_downloads",
                "list_cached_models",
                "list_cookbook_servers",
                "list_serve_presets",
            })
        if "web" in (intent.get("domains") or set()):
            relevant_tools.update(WEB_TOOL_NAMES)
            _blocked_web_tools = sorted(WEB_TOOL_NAMES & disabled_tools)
            if _blocked_web_tools:
                logger.info(
                    "[agent-intent] web domain selected but search tools remain disabled=%s",
                    _blocked_web_tools,
                )
        # Explicit navigation must work even when vector retrieval is offline.
        if (mcp_mgr and "builtin_browser" not in disabled_tools
                and (_BROWSER_REQUEST.search(last_user or "") or is_site_search(last_user))):
            relevant_tools.update(
                t["qualified_name"] for t in mcp_mgr.get_all_tools(mcp_disabled_map)
                if t["server_id"] == "builtin_browser" and t["name"] in _BROWSER_ACTIONS
                and not t["is_disabled"] and t["qualified_name"] not in disabled_tools
            )
        if "ui" in (intent.get("domains") or set()):
            relevant_tools.add("ui_control")

    # An active workspace IS the file-work signal. Keep the whole files
    # domain — including write_file, edit_file and bash — on every turn, not
    # only when the wording happens to name a file. See
    # _with_workspace_file_tools().
    if not guide_only:
        relevant_tools = _with_workspace_file_tools(relevant_tools, workspace)

    # If this turn targets the open document, keep editing tools available
    # regardless of which selection path (RAG, keyword, caller-provided) ran.
    # Do not leak document tools into unrelated turns just because the editor
    # panel is open.
    if relevant_tools is not None and active_document_relevant:
        relevant_tools.update({"edit_document", "update_document", "suggest_document"})

    # Current-turn chat uploads are real files under the upload/data root. Make
    # the read-side file/document tools visible immediately so the agent can
    # inspect files whose inline text was truncated or omitted.
    if not guide_only and uploaded_files:
        if relevant_tools is None:
            from src.tool_index import ALWAYS_AVAILABLE
            relevant_tools = set(ALWAYS_AVAILABLE)
        relevant_tools.update({"read_file", "grep", "ls", "manage_documents"})

    # Per-request forced tools are stronger than retrieval. Explicit search
    # settings make web tools visible even when tool RAG misses them;
    # route-level disabled_tools decides what remains allowed.
    if not guide_only and forced_tools:
        forced_set = {t for t in forced_tools if t not in disabled_tools}
        if relevant_tools is None:
            from src.tool_index import ALWAYS_AVAILABLE
            relevant_tools = set(ALWAYS_AVAILABLE)
        relevant_tools.update(forced_set)

    # The skill index injected by _build_system_prompt tells the model to
    # call `manage_skills action=view`, and Jaccard-matched skills are pasted
    # into the prompt as procedures to follow — but neither path goes through
    # tool selection, so the model can be handed a procedure naming tools
    # (grep, read_file, ...) that aren't in its schema list. Keep the schemas
    # in lockstep: manage_skills is callable whenever any skill is indexed,
    # and a matched skill's declared requires_toolsets ride along with it.
    if (
        not guide_only
        and relevant_tools is not None
        and not low_signal_turn
        and (
            "manage_skills" not in disabled_tools
            or (PLAN_MODE_MARKER in disabled_tools and "skill" not in disabled_tools)
        )
    ):
        try:
            from services.memory.skills import SkillsManager
            from src.constants import DATA_DIR
            _skills_on = True
            _prefs = {}
            try:
                from routes.prefs_routes import _load_for_user as _load_prefs
                _prefs = _load_prefs(owner) or {}
                _skills_on = _prefs.get("skills_enabled", True)
            except Exception:
                pass
            try:
                _skill_max_items = max(
                    0, min(6, int(_prefs.get("skill_max_injected", 3)))
                )
            except (TypeError, ValueError):
                _skill_max_items = 3
            _sm = SkillsManager(DATA_DIR)
            _owner_skills = _sm.catalog.load_metadata(owner=owner) if _skills_on else []
            _has_skills = bool(_owner_skills)
            if _skills_on and not _has_skills:
                try:
                    _has_skills = bool(_sm.registry.external_rows(
                        owner=owner, apply_eligibility=False
                    ))
                except Exception:
                    _has_skills = False
            if _has_skills:
                relevant_tools.add("manage_skills")
                try:
                    from src.skill_rollout import skill_reader_enabled
                    from src.tool_policy import known_tool_names

                    _reader_on = bool(skill_reader_enabled())
                    _known = known_tool_names()
                    _active_toolsets = _known - set(disabled_tools)
                except Exception:
                    _reader_on = False
                    _known = set()
                    _active_toolsets = set()
                if _reader_on:
                    relevant_tools.add("skill")
                    try:
                        # Prompt selection stays managed-only in slice 1: do not
                        # inject external rows into prompts or unlock tools from them.
                        skill_selection = _sm.select_for_turn(
                            retrieval_query,
                            owner=owner,
                            active_toolsets=_active_toolsets,
                            max_items=_skill_max_items,
                        )
                        for _sk in skill_selection:
                            if _sk.get("source") == "external":
                                continue
                            relevant_tools.update(
                                t for t in (_sk.get("requires_toolsets") or [])
                                if t in _known and t not in disabled_tools
                            )
                    except Exception as _e:
                        logger.debug(f"[tool-rag] skill selection skipped: {_e}")
                elif retrieval_query:
                    # Legacy path: validate against every known executable tool,
                    # not just TOOL_SECTIONS — code-nav tools (grep/glob/ls)
                    # ship as schemas without a prompt-prose section.
                    for _sk in _sm.get_relevant_skills(
                        retrieval_query, skills=_owner_skills,
                        threshold=0.25, max_items=3,
                        active_toolsets=_active_toolsets,
                    ):
                        if _sk.get("source") == "external":
                            continue
                        relevant_tools.update(
                            t for t in (_sk.get("requires_toolsets") or [])
                            if t in _known and t not in disabled_tools
                        )
        except Exception as _e:
            logger.debug(f"[tool-rag] skill-aware tool include skipped: {_e}")

    intent_domains = set(intent.get("domains") or set())
    zephyrus_doc_finetune_mode = (
        zephyrus_qwen_finetune_model
        and ("documents" in intent_domains or active_document_relevant)
        and "files" not in intent_domains
        and not guide_only
    )
    zephyrus_notes_finetune_mode = (
        zephyrus_qwen_finetune_model
        and not zephyrus_doc_finetune_mode
        and _looks_like_notes_turn(last_user)
        and "files" not in intent_domains
        and not guide_only
    )
    zephyrus_doc_stream_create_mode = zephyrus_doc_finetune_mode and prompt_active_document is None
    if zephyrus_doc_finetune_mode and relevant_tools is not None:
        if prompt_active_document is not None:
            relevant_tools = {
                "edit_document", "update_document", "suggest_document",
                "ask_user", "update_plan",
            }
        else:
            relevant_tools = {"create_document", "ask_user", "update_plan"}
        logger.info("[agent-intent] zephyrus doc finetune tool clamp=%s", sorted(relevant_tools))
    elif zephyrus_notes_finetune_mode and relevant_tools is not None:
        relevant_tools = {"manage_notes", "ask_user", "update_plan"}
        logger.info("[agent-intent] zephyrus notes finetune tool clamp=%s", sorted(relevant_tools))

    if (
        relevant_tools is not None
        and active_document_relevant
        and "files" not in intent_domains
        and not uploaded_files
        and not workspace
    ):
        _doc_irrelevant_file_tools = {
            "append_file",
            "bash",
            "edit_file",
            "glob",
            "grep",
            "ls",
            "read_file",
            "replace_file",
            "run_shell",
            "write_file",
        }
        _removed_doc_file_tools = sorted(relevant_tools & _doc_irrelevant_file_tools)
        if _removed_doc_file_tools:
            relevant_tools.difference_update(_doc_irrelevant_file_tools)
            logger.info(
                "[agent-intent] active document turn removed file tools=%s",
                _removed_doc_file_tools,
            )

    if relevant_tools is not None:
        logger.info("[agent-intent] selected_tools=%s", sorted(relevant_tools)[:50])

    return ToolSelection(
        relevant_tools=relevant_tools,
        skill_selection=skill_selection,
        zephyrus_doc_finetune_mode=zephyrus_doc_finetune_mode,
        zephyrus_notes_finetune_mode=zephyrus_notes_finetune_mode,
        zephyrus_doc_stream_create_mode=zephyrus_doc_stream_create_mode,
    )
