"""Tool-schema selection for the agent loop.

Native function schemas, MCP schemas, admin gating, the skill reader, and
disabled-tool filtering are policy decisions. Keeping them out of the loop
makes the policy testable and the round body smaller.
"""
from __future__ import annotations

import logging
from typing import Optional

from src.action_intents import is_site_search
from src.tool_policy import WEB_TOOL_NAMES
from src.agent_tools import FUNCTION_TOOL_SCHEMAS
from src.agent.prompt_builder import _ADMIN_SCHEMA_NAMES, _ADMIN_TOOLS

logger = logging.getLogger(__name__)


def build_tool_schemas(
    *,
    force_answer: bool,
    is_api_model: bool,
    relevant_tools: Optional[set],
    needs_admin: bool,
    mcp_schemas: list,
    zephyrus_qwen_finetune_model: bool,
    disabled_tools: set,
    mcp_keywords: frozenset,
    last_user: str,
    owner: Optional[str],
    first_round: bool = True,
) -> list:
    """Return the schemas to send for this round."""
    if force_answer:
        # The loop-breaker decided the model has enough information; send no
        # tools so it must write the answer.
        return []

    if disabled_tools:
        mcp_schemas = [
            schema for schema in mcp_schemas
            if (name := schema.get("function", {}).get("name", "")) not in disabled_tools
            and not ("builtin_browser" in disabled_tools and name.startswith("mcp__builtin_browser__"))
        ]

    if not is_api_model:
        # Local/text-only models only get MCP schemas when the turn mentions
        # an MCP-shaped capability.
        wants_mcp = any(kw in last_user.lower() for kw in mcp_keywords)
        return [
            schema for schema in mcp_schemas
            if wants_mcp or schema.get("function", {}).get("name") in (relevant_tools or ())
        ]

    try:
        from src.skill_rollout import skill_reader_available

        reader_available = skill_reader_available(owner, disabled_tools)
    except Exception:
        reader_available = False

    if relevant_tools:
        # _build_base_prompt unions _ADMIN_TOOLS into the prompt sections when
        # admin intent fires. The schema list must offer the same names, or
        # the model reads prose describing tools it cannot call.
        schema_names = set(relevant_tools)
        if needs_admin:
            schema_names |= _ADMIN_TOOLS
        base_schemas = [
            s
            for s in FUNCTION_TOOL_SCHEMAS
            if s.get("function", {}).get("name") in schema_names
            and (s.get("function", {}).get("name") != "skill" or reader_available)
        ]
        mcp_filtered = [
            s
            for s in mcp_schemas
            if s.get("function", {}).get("name") in relevant_tools
        ]
        all_tool_schemas = base_schemas + mcp_filtered
    else:
        base_schemas = (
            FUNCTION_TOOL_SCHEMAS
            if needs_admin
            else [
                s
                for s in FUNCTION_TOOL_SCHEMAS
                if s.get("function", {}).get("name") not in _ADMIN_SCHEMA_NAMES
            ]
        )
        if not reader_available:
            base_schemas = [
                s
                for s in base_schemas
                if s.get("function", {}).get("name") != "skill"
            ]
        all_tool_schemas = base_schemas + mcp_schemas

    if zephyrus_qwen_finetune_model:
        all_tool_schemas = []

    if disabled_tools:
        all_tool_schemas = [
            t
            for t in all_tool_schemas
            if t.get("function", {}).get("name") not in disabled_tools
            and t.get("name") not in disabled_tools
        ]
    # Direct HTTP retrieval and generic search repeatedly displaced on-site
    # navigation. Prefer the browser first, retaining fallback on later rounds.
    if first_round and is_site_search(last_user):
        names = {s.get("function", {}).get("name") for s in all_tool_schemas}
        if {"mcp__builtin_browser__browser_navigate", "mcp__builtin_browser__browser_snapshot"} <= names:
            all_tool_schemas = [
                s for s in all_tool_schemas if s.get("function", {}).get("name") not in WEB_TOOL_NAMES
            ]
    return all_tool_schemas
