"""Token, speed, and context metrics for the agent loop."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional


@dataclass
class TurnMetrics:
    """Inputs for one turn's final metrics."""

    messages: List[Dict]
    full_response: str
    total_duration: float
    time_to_first_token: Optional[float]
    context_length: int
    real_input_tokens: int
    real_output_tokens: int
    has_real_usage: bool
    tool_events: list
    round_texts: list
    model: str = ""
    last_round_input_tokens: int = 0
    prep_timings: Optional[Dict[str, float]] = None
    backend_gen_tps: float = 0
    backend_prefill_tps: float = 0


def compute_turn_metrics(state: TurnMetrics) -> dict:
    """Preferred metrics entry point; keeps the historical helper as a shim."""
    return _compute_final_metrics(
        state.messages,
        state.full_response,
        state.total_duration,
        state.time_to_first_token,
        state.context_length,
        state.real_input_tokens,
        state.real_output_tokens,
        state.has_real_usage,
        state.tool_events,
        state.round_texts,
        model=state.model,
        last_round_input_tokens=state.last_round_input_tokens,
        prep_timings=state.prep_timings,
        backend_gen_tps=state.backend_gen_tps,
        backend_prefill_tps=state.backend_prefill_tps,
    )


def _compute_final_metrics(
    messages: List[Dict],
    full_response: str,
    total_duration: float,
    time_to_first_token,
    context_length: int,
    real_input_tokens: int,
    real_output_tokens: int,
    has_real_usage: bool,
    tool_events: list,
    round_texts: list,
    model: str = "",
    last_round_input_tokens: int = 0,
    prep_timings: Optional[Dict[str, float]] = None,
    backend_gen_tps: float = 0,
    backend_prefill_tps: float = 0,
) -> dict:
    """Compute token counts, TPS, and build the final metrics dict."""
    if has_real_usage:
        input_tokens = real_input_tokens
        output_tokens = real_output_tokens
    else:
        # Preserve the historical trailing newline per message: the estimate
        # is len(content + "\n") // 4, not len(join(content)) // 4.
        input_content = "".join(
            msg["content"] + "\n"
            for msg in messages
            if isinstance(msg.get("content"), str)
        )
        input_tokens = len(input_content) // 4
        output_tokens = len(full_response) // 4
    # Prefer the backend's true generation speed (llama.cpp
    # timings.predicted_per_second) — pure decode, no prefill/tool/network time.
    # Fall back to tokens/wall-clock only when the backend didn't report it
    # (e.g. cloud APIs without timings); that figure reads low because
    # total_duration includes prefill + agent overhead.
    if backend_gen_tps and backend_gen_tps > 0:
        tps = backend_gen_tps
    else:
        tps = output_tokens / total_duration if total_duration > 0 else 0
    # Use last round's input tokens for context % (peak usage) when available
    ctx_tokens = last_round_input_tokens if last_round_input_tokens > 0 else input_tokens
    ctx_pct = min(round((ctx_tokens / context_length) * 100, 1), 100.0) if context_length else 0

    metrics = {
        "response_time": round(total_duration, 2),
        "time_to_first_token": round(time_to_first_token, 2) if time_to_first_token else 0,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "tokens_per_second": round(tps, 2),
        # True decode speed when the backend reported it; "computed" = the
        # tokens/wall-clock fallback (reads low — includes prefill/overhead).
        "tps_source": "backend" if (backend_gen_tps and backend_gen_tps > 0) else "computed",
        "total_tokens": input_tokens + output_tokens,
        "context_length": context_length,
        "context_percent": ctx_pct,
        "usage_source": "real" if has_real_usage else "estimated",
        "model": model,
    }
    if backend_prefill_tps and backend_prefill_tps > 0:
        metrics["prefill_tps"] = round(backend_prefill_tps, 2)
    if prep_timings:
        prep_total = round(sum(prep_timings.values()), 3)
        metrics["agent_prep_time"] = prep_total
        metrics["agent_model_wait_time"] = round(max((time_to_first_token or 0) - prep_total, 0), 3)
        metrics["agent_prep_breakdown"] = {
            key: round(value, 3) for key, value in prep_timings.items()
        }
    if tool_events:
        metrics["tool_events"] = tool_events
        metrics["round_texts"] = round_texts
    return metrics


# ── Completion verifier ──
# Tools whose effects produce a checkable artifact. A turn that used one of
# these is "effectful" and worth an independent completion check; pure
# read-only / Q&A turns are not.
