"""One context-local budget shared by a detached turn and its descendant tasks."""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import Lock
import json


@dataclass
class TurnBudget:
    limit: int
    reserved: int = 0
    reported: int = 0
    estimated: int = 0
    attempts: int = 0
    denied: int = 0
    lock: Lock = field(default_factory=Lock, repr=False, compare=False)

    def reserve(self, messages, tools, max_tokens, *, require_full=False):
        from src.model_context import estimate_tokens

        prompt = estimate_tokens(messages)
        if tools:
            prompt += estimate_tokens([{"content": json.dumps(tools, ensure_ascii=False)}])
        with self.lock:
            available = self.limit - self.reported - self.estimated - self.reserved - prompt
            if available <= 0 or (require_full and (not max_tokens or max_tokens < 0 or max_tokens > available)):
                self.denied += 1
                return None
            output = min(max_tokens, available) if max_tokens and max_tokens > 0 else available
            self.reserved += prompt + output
            self.attempts += 1
            return Reservation(self, prompt, output)


@dataclass
class Reservation:
    budget: TurnBudget
    prompt: int
    output: int
    input_used: int = 0
    output_used: int = 0
    generated_chars: int = 0
    settled: bool = False

    def observe(self, chunk):
        if not chunk.startswith("data: ") or chunk.startswith("data: [DONE]"):
            return
        try:
            event = json.loads(chunk[6:])
        except ValueError:
            return
        if not isinstance(event, dict):
            return
        if event.get("type") == "usage":
            usage = event.get("data")
            if isinstance(usage, dict):
                for key, attr in (("input_tokens", "input_used"), ("output_tokens", "output_used")):
                    value = usage.get(key)
                    if type(value) is int and value > 0:
                        setattr(self, attr, value)
        elif event.get("type") == "tool_calls":
            self.generated_chars += len(json.dumps(event.get("calls"), ensure_ascii=False))
        elif isinstance(event.get("delta"), str):
            self.generated_chars += len(event["delta"])

    def nonstream_result(self, usage, response):
        self.generated_chars = len(response) if isinstance(response, str) else 0
        for key, attr in (("prompt_tokens", "input_used"), ("completion_tokens", "output_used")):
            value = usage.get(key)
            if type(value) is int and value > 0:
                setattr(self, attr, value)

    def settle(self):
        with self.budget.lock:
            if self.settled:
                return
            self.settled = True
            budget = self.budget
            budget.reserved -= self.prompt + self.output
            budget.reported += self.input_used + self.output_used
            if not self.input_used:
                budget.estimated += self.prompt
            if not self.output_used:
                budget.estimated += (self.generated_chars * 3 + 9) // 10


# Context propagation shares the mutable object with asyncio.create_task children.
# Admission and settlement contain no awaits. Separate turns get separate objects.
current_budget: ContextVar[TurnBudget | None] = ContextVar("zephyrus_turn_budget", default=None)
