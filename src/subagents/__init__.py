"""Dynamic subagent orchestration for Zephyrus.

The package is a thin layer over the existing harness primitives:

* ``stream_llm_with_fallback`` for model calls;
* ``execute_tool_block`` + ``ToolPolicy`` for tool execution and permissions;
* ``trim_for_context`` / ``estimate_tokens`` for context management;
* ``agent_runs`` / ``session_manager`` for streaming and sessions.

It does not reimplement model adapters, tool handlers, or the chat loop.
"""

from src.subagents.manager import (
    AgentSpec,
    ParentContext,
    SubagentLimits,
    SubagentManager,
    configured_limits,
    forget_session,
    get_manager,
    get_or_create_manager,
    reset_for_tests,
    shutdown_all,
)
from src.subagents.profiles import AgentProfile, get_profile, list_profiles, resolve_profile
from src.subagents.state import AgentRecord, AgentStatus, SubagentError

__all__ = [
    "AgentProfile",
    "AgentRecord",
    "AgentSpec",
    "AgentStatus",
    "ParentContext",
    "SubagentError",
    "SubagentLimits",
    "SubagentManager",
    "configured_limits",
    "forget_session",
    "get_manager",
    "get_or_create_manager",
    "get_profile",
    "list_profiles",
    "reset_for_tests",
    "resolve_profile",
    "shutdown_all",
]
