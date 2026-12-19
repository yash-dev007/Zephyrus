"""Per-turn tool policy composition for agent execution."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Iterable, Mapping, Optional, Set, Tuple

from src.action_intents import requests_no_web


GUIDE_ONLY_DIRECTIVE = (
    "## GUIDE-ONLY MODE - TOOL POLICY\n"
    "The latest user turn explicitly forbids tool use. Do not call tools, do not "
    "run shell commands, and do not inspect local files or the environment. "
    "Answer from the supplied information in the user's requested format. "
    "For requested code or scripts, provide the smallest complete solution for "
    "the specified environment. Check constraints together, preserve unrelated "
    "behavior and avoid unnecessary dependencies. For a fixed set of inputs, "
    "resolve the constraints before writing code and apply the resulting edit "
    "directly. Build a general solver only if requested. Do not claim execution. "
    "Ask for local output only if it is needed to answer."
)

WEB_TOOL_NAMES = frozenset({"web_search", "web_fetch"})


def tool_toggle_enabled(value: object) -> bool:
    """Return true only for explicit true-like tool toggle values."""

    return str(value).lower() == "true"


def tool_toggle_explicitly_denied(value: object) -> bool:
    """Return true when a caller explicitly supplied a non-true toggle value."""

    return value is not None and not tool_toggle_enabled(value)


def is_web_search_explicitly_denied(allow_web_search: object) -> bool:
    """Whether the web-search agent toggle was explicitly set to false."""

    return tool_toggle_explicitly_denied(allow_web_search)


def web_search_enabled_for_turn(allow_web_search: object, use_web: object = None) -> bool:
    """Return true only when this request explicitly enables web search.

    The composer sends ``allow_web_search``. Older clients send ``use_web``.
    If both are present, an explicit ``allow_web_search=false`` wins so a
    stale or conflicting intent path cannot re-enable web tools.
    """

    return tool_toggle_enabled(use_web if allow_web_search is None else allow_web_search)


_COMMON_TOOL_NAMES = {
    "api_call",
    "app_api",
    "ask_teacher",
    "ask_user",
    "bash",
    "builtin_browser",
    "cancel_download",
    "chat_with_model",
    "create_document",
    "create_session",
    "download_model",
    "edit_document",
    "edit_file",
    "edit_image",
    "generate_image",
    "glob",
    "grep",
    "list_cached_models",
    "list_cookbook_servers",
    "list_downloads",
    "list_models",
    "list_serve_presets",
    "list_served_models",
    "list_sessions",
    "ls",
    "manage_calendar",
    "manage_contact",
    "manage_documents",
    "manage_endpoints",
    "manage_mcp",
    "manage_memory",
    "manage_notes",
    "manage_research",
    "manage_session",
    "manage_settings",
    "manage_skills",
    "manage_tasks",
    "manage_tokens",
    "manage_webhooks",
    "pipeline",
    "python",
    "read_file",
    "resolve_contact",
    "search_chats",
    "search_hf_models",
    "send_to_session",
    "serve_model",
    "serve_preset",
    "skill",
    "stop_served_model",
    "suggest_document",
    "trigger_research",
    "ui_control",
    "update_document",
    "update_plan",
    "vault_get",
    "vault_search",
    "vault_unlock",
    "web_fetch",
    "web_search",
    "write_file",
}


_GUIDE_ONLY_PATTERNS: Tuple[Tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern, re.IGNORECASE), reason)
    for pattern, reason in (
        (r"\bguide[-\s]?only mode\b", "guide-only mode requested"),
        (r"\bno[-\s]?tools? mode\b", "no-tools mode requested"),
        (r"\bdo not use (?:any )?tools?\b", "user forbade tool use"),
        (r"\bdon'?t use (?:any )?tools?\b", "user forbade tool use"),
        (r"\bnot allowed to use (?:any )?tools?\b", "user forbade tool use"),
        (r"\bnot allowed to:?.{0,120}\buse (?:any )?tools?\b", "user forbade tool use"),
        (r"\bask (?:me )?(?:for confirmation )?before using tools?\b", "user requested confirmation before tools"),
    )
)


@dataclass(frozen=True)
class ToolPolicy:
    """Effective tool behavior for one agent turn."""

    disabled_tools: frozenset[str] = frozenset()
    hidden_tools: frozenset[str] = frozenset()
    reasons: Mapping[str, str] = field(default_factory=dict)
    mode: str = "normal"
    block_all_tool_calls: bool = False
    disable_mcp: bool = False

    def __post_init__(self) -> None:
        # A policy remains a snapshot even when constructed with mutable inputs.
        object.__setattr__(self, "disabled_tools", _tool_name_set(self.disabled_tools))
        object.__setattr__(self, "hidden_tools", _tool_name_set(self.hidden_tools))
        object.__setattr__(self, "reasons", MappingProxyType(dict(self.reasons)))

    def all_disabled_names(self) -> Set[str]:
        return set(self.disabled_tools.union(self.hidden_tools))

    def blocks(self, tool_name: Optional[str]) -> bool:
        if not tool_name:
            return False
        return self.block_all_tool_calls or tool_name in self.disabled_tools or tool_name in self.hidden_tools

    def reason_for(self, tool_name: Optional[str]) -> str:
        if tool_name and tool_name in self.reasons:
            return self.reasons[tool_name]
        if self.block_all_tool_calls and self.mode == "guide_only":
            return "Tool use is disabled for this guide-only turn."
        return "Tool use is disabled for this turn."


def detect_guide_only_turn(message: object) -> Optional[str]:
    """Return a reason when the latest user turn strongly requests no tools."""

    if not isinstance(message, str) or not message.strip():
        return None
    text = " ".join(message.split()).replace("’", "\x27")
    for pattern, reason in _GUIDE_ONLY_PATTERNS:
        if pattern.search(text):
            return reason
    return None


def known_tool_names() -> Set[str]:
    """Best-effort set of native tool names for prompt hiding and denylisting."""

    names = set(_COMMON_TOOL_NAMES)
    try:
        from src.tool_schemas import FUNCTION_TOOL_SCHEMAS

        for schema in FUNCTION_TOOL_SCHEMAS:
            if not isinstance(schema, Mapping):
                continue
            function = schema.get("function")
            name = function.get("name") if isinstance(function, Mapping) else None
            name = name or schema.get("name")
            if isinstance(name, str) and name:
                names.add(name)
    except Exception:
        pass
    try:
        from src.agent_loop import TOOL_SECTIONS

        for key in TOOL_SECTIONS:
            group = key if isinstance(key, tuple) else (key,)
            names.update(name for name in group if isinstance(name, str) and name)
    except Exception:
        pass
    try:
        from src.tool_security import PLAN_MODE_READONLY_TOOLS, _PLAN_MODE_KNOWN_MUTATORS

        names.update(PLAN_MODE_READONLY_TOOLS)
        names.update(_PLAN_MODE_KNOWN_MUTATORS)
    except Exception:
        pass
    return names


def _tool_name_set(names: Optional[Iterable[str]]) -> frozenset[str]:
    if isinstance(names, str):
        return frozenset((names,)) if names else frozenset()
    return frozenset(str(name) for name in (names or ()) if name)


def build_effective_tool_policy(
    *,
    disabled_tools: Optional[Iterable[str]] = None,
    last_user_message: object = "",
) -> ToolPolicy:
    """Compose the effective policy for one agent turn.

    Existing callers still provide the already-composed disabled-tool denylist.
    This function adds higher-level turn policy on top so enforcement is not
    delegated to prompt compliance.
    """

    disabled = _tool_name_set(disabled_tools)
    if requests_no_web(last_user_message):
        disabled = disabled.union(WEB_TOOL_NAMES, {"builtin_browser", "trigger_research", "manage_research"})
    reasons = dict.fromkeys(disabled, "Tool is disabled for this request.")
    guide_reason = detect_guide_only_turn(last_user_message)
    if not guide_reason:
        return ToolPolicy(disabled_tools=disabled, reasons=reasons)

    hidden = known_tool_names()
    reasons.update(dict.fromkeys(hidden, f"{guide_reason}."))
    return ToolPolicy(
        disabled_tools=disabled.union(hidden),
        hidden_tools=frozenset(hidden),
        reasons=reasons,
        mode="guide_only",
        block_all_tool_calls=True,
        disable_mcp=True,
    )
