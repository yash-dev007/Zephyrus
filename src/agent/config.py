"""Typed configuration for one agent run."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from src.agent_tools import MAX_AGENT_ROUNDS


@dataclass(frozen=True)
class AgentRunConfig:
    """Everything one agent turn needs, in one object.

    ``stream_agent_loop_config(config)`` is the preferred entry point. The
    historical 24-parameter ``stream_agent_loop`` remains as a compatibility
    wrapper that builds this object.
    """

    endpoint_url: str
    model: str
    messages: list
    headers: Optional[dict] = None
    temperature: float = 0.3
    max_tokens: int = 4096
    prompt_type: Optional[str] = None
    max_rounds: int = MAX_AGENT_ROUNDS
    max_tool_calls: int = 0
    context_length: int = 0
    active_document: object = None
    session_id: Optional[str] = None
    disabled_tools: frozenset = frozenset()
    owner: Optional[str] = None
    relevant_tools: Optional[frozenset] = None
    fallbacks: tuple = ()
    plan_mode: bool = False
    approved_plan: Optional[str] = None
    tool_policy: object = None
    workspace: Optional[str] = None
    forced_tools: frozenset = frozenset()
    uploaded_files: tuple = ()
    workload: str = "foreground"
    is_teacher_run: bool = False
    incognito: bool = False
    initial_web_sources: tuple = ()
