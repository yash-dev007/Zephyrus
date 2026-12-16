"""System-prompt assembly for the agent loop."""
from __future__ import annotations

import logging
import os
from typing import Dict, List, Optional

from src.settings import get_setting
from src.tool_security import PLAN_MODE_MARKER
from src.tool_execution import _resolve_tool_path_in_workspace
from src.agent.prompts import (
    TOOL_SECTIONS,
    _AGENT_PREAMBLE,
    _AGENT_RULES,
    _API_AGENT_RULES,
    _domain_rules_for_tools,
)

logger = logging.getLogger(__name__)
_ADMIN_SCHEMA_NAMES = frozenset([
    "manage_session", "manage_skills", "manage_tasks",
    "manage_endpoints", "manage_mcp", "manage_webhooks", "manage_tokens",
    "manage_documents", "manage_settings",
    "create_session", "list_sessions", "send_to_session", "pipeline",
    "ask_teacher", "list_models", "search_chats",
])


def get_builtin_overrides() -> dict:
    """User overrides for built-in tool descriptions (TOOL_SECTIONS).
    Stored globally in settings.json so the user can preview + edit how
    the assistant is told to use a native tool, with a revert path."""
    try:
        ov = get_setting("builtin_tool_overrides", {})
        return ov if isinstance(ov, dict) else {}
    except Exception as e:
        logger.warning("Failed to load builtin tool overrides, using defaults", exc_info=e)
        return {}


def _section_text(name: str, default: str, overrides: Optional[dict] = None) -> str:
    """Effective TOOL_SECTIONS text for a tool — user override if set,
    else the shipped default.

    ``overrides`` lets callers fetch the settings dict once per prompt build
    instead of once per tool.
    """
    ov = overrides if overrides is not None else get_builtin_overrides()
    val = ov.get(name)
    return val if isinstance(val, str) and val.strip() else default


def _assemble_prompt(tool_names: set, disabled_tools: set = None, compact: bool = False) -> str:
    """Build the system prompt with only the specified tools included."""
    disabled = disabled_tools or set()
    included = tool_names - disabled
    overrides = get_builtin_overrides()

    if compact:
        tool_lines = [f"- `{name}`" for name in TOOL_SECTIONS if name in included]
        # Executable tools such as grep/glob/ls ship as schemas without a
        # TOOL_SECTIONS prose entry. List them too so the compact prompt does
        # not under-report the tools the model can actually call.
        tool_lines.extend(
            f"- `{name}`" for name in sorted(included - set(TOOL_SECTIONS))
        )
        parts = [
            "You are Zephyrus, a practical assistant working with the user in this app, with native tool/function calling. "
            "Only the tool schemas provided by the API are available for this turn. "
            "Use native tool calls when action is needed; do not write tool syntax or tool instructions in chat.",
            "## Available tools\n" + ("\n".join(tool_lines) if tool_lines else "none"),
            _API_AGENT_RULES,
        ]
        parts.extend(_domain_rules_for_tools(included))
        return "\n\n".join(parts)

    parts = [_AGENT_PREAMBLE]

    # Collect full-block tool sections (with examples)
    full_blocks = []
    # Collect one-liner tool sections
    one_liners = []

    for name, _default_section in TOOL_SECTIONS.items():
        if name not in included:
            continue
        section = _section_text(name, _default_section, overrides)
        if section.startswith("- "):
            one_liners.append(section)
        elif section.startswith(("```", "-")):
            full_blocks.append(section)
        else:
            one_liners.append(f"- `{name}` {section}")

    if full_blocks:
        parts.append("\n\n".join(full_blocks))

    if one_liners:
        parts.append("## Additional tools\n" + "\n".join(one_liners))

    parts.append(_AGENT_RULES)
    parts.extend(_domain_rules_for_tools(included))
    return "\n\n".join(parts)


# Legacy: full prompt with all tools (fallback when RAG unavailable)
_PROJECT_INSTRUCTION_FILES = ("AGENTS.md", "ZEPHYRUS.md")
_PROJECT_INSTRUCTIONS_MAX_CHARS = 12000


def load_project_instructions(workspace: Optional[str]) -> Optional[str]:
    """Return the workspace's project instruction file content, if present.

    The result is capped so a huge file cannot crowd out the conversation.
    Symlinks that escape the workspace root are ignored.
    """
    if not workspace:
        return None
    for name in _PROJECT_INSTRUCTION_FILES:
        try:
            real = _resolve_tool_path_in_workspace(workspace, name)
            if not os.path.isfile(real):
                continue
            with open(real, "r", encoding="utf-8", errors="replace") as fh:
                text = fh.read(_PROJECT_INSTRUCTIONS_MAX_CHARS + 1)
        except (OSError, ValueError):
            continue
        text = text.strip()
        if not text:
            continue
        if len(text) > _PROJECT_INSTRUCTIONS_MAX_CHARS:
            text = text[:_PROJECT_INSTRUCTIONS_MAX_CHARS].rstrip() + "\n… [truncated]"
        return f"PROJECT INSTRUCTIONS ({name})\n{text}"
    return None


_ADMIN_TOOLS = set(_ADMIN_SCHEMA_NAMES)

def _build_base_prompt(
    disabled_tools,
    mcp_mgr,
    needs_admin,
    relevant_tools=None,
    mcp_disabled_map=None,
    compact: bool = False,
    owner: Optional[str] = None,
    suppress_local_context: bool = False,
    suppress_skills: bool = False,
    skill_query: str = "",
    skill_suggestions: Optional[List[Dict]] = None,
    skill_max_items: int = 6,
    build_prompt: bool = True,
):
    """Build the agent prompt with only relevant tools included.

    If relevant_tools is provided (from RAG retrieval), only those tools
    are shown with full descriptions. Otherwise falls back to full prompt.
    """
    from src.tool_index import ALWAYS_AVAILABLE

    disabled = set(disabled_tools or [])
    if not get_setting("image_gen_enabled", False):
        disabled.add("generate_image")
    # Release 2 rollout: the read-only reader ships together with bounded
    # suggestions. When the switch is off (or the mixed skills tool is
    # explicitly disabled), keep it out of the prompt and schema surface.
    from src.skill_rollout import skill_reader_enabled

    _reader_on = skill_reader_enabled()
    if not _reader_on or (
        "manage_skills" in disabled and PLAN_MODE_MARKER not in disabled
    ):
        disabled.add("skill")

    agent_prompt = ""
    if build_prompt:
        if relevant_tools is not None:
            # RAG mode: trust the relevant_tools set as already-composed.
            # get_tools_for_query starts from ALWAYS_AVAILABLE and may
            # *discard* tools that conflict with the query's intent (e.g.
            # drop manage_memory for clear contact-save patterns). Unioning
            # ALWAYS_AVAILABLE back in here used to silently undo those
            # drops. Only force-include the irreducible loop primitives
            # (ask_user, update_plan) as belt-and-suspenders.
            tool_names = set(relevant_tools) | {"ask_user", "update_plan"}
            if needs_admin:
                tool_names |= _ADMIN_TOOLS
            agent_prompt = _assemble_prompt(tool_names, disabled, compact=compact)
        else:
            # Fallback: full prompt (RAG unavailable)
            tool_names = set(TOOL_SECTIONS.keys())
            if not needs_admin:
                # At least strip the management section
                mgmt_tools = set(TOOL_SECTIONS.keys()) - set(ALWAYS_AVAILABLE) - {
                    "generate_image", "suggest_document",
                    "chat_with_model", "ask_teacher", "list_models",
                }
                tool_names -= mgmt_tools
            agent_prompt = _assemble_prompt(tool_names, disabled, compact=compact)

    # Inject the Level-0 skill index — one line per skill so the agent
    # knows what canonical procedures exist. Includes published skills
    # plus teacher-escalation drafts (auto-written when the student
    # fails a task; appear here on the very next turn so the student
    # can apply them immediately). Full SKILL.md fetched on demand via
    # `manage_skills view name=...`. Gating mirrors index_for: platform
    # + requires_toolsets + fallback_for_toolsets.
    #
    # SECURITY: skill `name` and `description` are user-editable, so the
    # index block is returned SEPARATELY (not appended to agent_prompt).
    # The caller wraps it in untrusted_context_message and ships it as a
    # user-role message — same treatment as the matched-skills block.
    skill_index_block = ""
    if not suppress_local_context and not suppress_skills:
        try:
            from services.memory.skills import SkillsManager
            from src.constants import DATA_DIR
            _sm = SkillsManager(DATA_DIR)
            # Use the full executable-tool set, not just the prose sections:
            # code-nav tools (grep/glob/ls) ship as schemas without a
            # TOOL_SECTIONS entry, and gating on the smaller set hid skills
            # that the model could actually run.
            try:
                from src.tool_policy import known_tool_names as _known_tool_names
                active_tools = list(_known_tool_names() - set(disabled or []))
            except Exception:
                active_tools = list(set(TOOL_SECTIONS.keys()) - set(disabled or []))
            skill_idx = (
                None
                if _reader_on
                else _sm.index_for(owner=owner, active_toolsets=active_tools)
            )

            if _reader_on and "skill" not in disabled:
                # Release 2: bounded, ranked catalogue. Up to six descriptions
                # inside 2 KiB UTF-8; no full index and no "authoritative"
                # language. Reuse the turn's selection when the caller already
                # computed it so prompt and tool schemas agree.
                from services.memory.skill_catalog import (
                    render_bounded_suggestions_with_entries,
                )

                rows = skill_suggestions
                if rows is None:
                    rows = _sm.select_for_turn(
                        skill_query,
                        owner=owner,
                        active_toolsets=active_tools,
                        max_items=skill_max_items,
                    )
                bounded, included = render_bounded_suggestions_with_entries(
                    rows, max_items=skill_max_items
                )
                included_names = [s.get("name", "") for s in included]
                if included_names:
                    try:
                        _sm.record_matches(included_names, owner=owner)
                    except Exception:
                        pass
                if bounded:
                    skill_index_block = "\n\n" + bounded
            elif skill_idx and "manage_skills" not in disabled:
                lines = ["## Available skills",
                         "Procedures the assistant should consult before doing domain work. "
                         "Fetch the full procedure with `manage_skills` action=view name=<name> "
                         "when one looks relevant. Entries tagged `(draft)` were written by the "
                         "teacher-escalation loop after a prior failure — treat them as unverified "
                         "guidance and confirm they work before relying on them."]
                by_cat: dict[str, list] = {}
                for s in skill_idx:
                    by_cat.setdefault(s["category"], []).append(s)
                for cat in sorted(by_cat):
                    lines.append(f"\n**{cat}**")
                    for s in by_cat[cat]:
                        badge = " *(draft)*" if s.get("status") == "draft" else ""
                        lines.append(f"- `{s['name']}` — {s['description']}{badge}")
                skill_index_block = "\n\n" + "\n".join(lines)
        except Exception as _e:
            # Skill index is a soft enhancement — never fail prompt assembly on it.
            logger.debug(f"Skill-index injection skipped: {_e}")

    return agent_prompt, skill_index_block

