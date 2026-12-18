"""Loop guards, verifier, and empty-response fallback for the agent loop."""
from __future__ import annotations

import json
import logging
import re
from typing import Dict

from src.prompt_security import untrusted_context_message
from src.agent.events import sse
from src.agent.text import _strip_think_blocks

logger = logging.getLogger(__name__)
_VERIFIER_EFFECTFUL_TOOLS = {
    "create_document", "update_document", "edit_document",
    "bash", "python", "write_file", "edit_file",
}
_VERIFIER_MAX_ROUNDS = 2  # cap re-verify cycles per turn — never loop forever


def _build_actions_snapshot(tool_events: list, limit: int = 8000) -> str:
    """Compact record of what the agent actually did this turn, for the
    verifier to judge against. One block per tool execution: the command and
    a head of its output."""
    if limit <= 0:
        return ""
    parts = []
    remaining = limit
    # Reserve room for the latest results first. A follow-up verification
    # must see the repair even when earlier rounds filled the evidence budget.
    for ev in reversed(tool_events):
        tool = ev.get("tool", "?")
        cmd = (ev.get("command") or "").strip()
        out = (ev.get("output") or "").strip()
        rc = ev.get("exit_code")
        head = f"[{tool}] {cmd[:600]}" if cmd else f"[{tool}]"
        rc_s = f" (exit {rc})" if rc not in (None, 0) else ""
        body = (out[:1200] + " …") if len(out) > 1200 else (out or "(no output)")
        block = f"{head}{rc_s}\n-> {body}"
        if len(block) > remaining:
            parts.append(block[:remaining])
            break
        parts.append(block)
        remaining -= len(block) + 2
        if remaining <= 0:
            break
    return "\n\n".join(reversed(parts))


async def _run_verifier_subagent(
    instruction: str, actions_snapshot: str,
    *, endpoint_url: str, model: str, headers: dict,
) -> list:
    """Fresh-context completion verifier. A second model instance with NO
    shared history reads the user's request + a record of what the agent did
    and judges whether the task is genuinely complete. The independent context
    is the whole point: a model checking its own work rationalizes; one that
    didn't do the work reads it cold. Returns a list of failure reasons
    (empty = pass, or silently empty on any error so it can't block a valid
    completion)."""
    from src.llm_core import llm_call_async
    prompt = (
        "You are an independent verifier. Another assistant just claimed the "
        "following task is complete. Using ONLY the request and the record of "
        "what it actually did, decide whether that claim is correct. Be strict: "
        "only say SUCCESS if the work genuinely satisfies the request.\n\n"
        "<checklist>\n"
        "1. Every concrete deliverable the request asked for was actually produced\n"
        "2. Outputs/edits match what was asked — nothing missing, no extra or unrequested changes\n"
        "3. Tool results show success, not errors or empty output that got ignored\n"
        "4. Anything the request said to leave alone was left unchanged\n"
        "</checklist>\n\n"
        "Reason briefly (2-3 sentences max). Then output EXACTLY one of:\n"
        "  VERIFICATION: SUCCESS\n"
        "  VERIFICATION: FAIL: <one short sentence per issue, semicolon-separated>\n"
        "Output nothing after the VERIFICATION line."
    )
    try:
        raw = await llm_call_async(
            url=endpoint_url, model=model,
            messages=[
                {"role": "system", "content": prompt},
                untrusted_context_message("task and action evidence", json.dumps({
                    "user_request": (instruction or "")[:4000],
                    "actions_taken": actions_snapshot[:8000],
                }, ensure_ascii=False)),
            ],
            headers=headers, temperature=0.0, max_tokens=600, timeout=60,
        )
    except Exception as e:
        logger.warning(f"[agent] verifier subagent failed: {e}")
        return []
    raw = _strip_think_blocks(raw or "")
    lines = raw.strip().splitlines()
    verdict = lines[-1].strip() if lines else ""
    if verdict == "VERIFICATION: SUCCESS":
        return []
    if verdict.startswith("VERIFICATION: FAIL:"):
        reasons = [r.strip() for r in verdict.removeprefix("VERIFICATION: FAIL:").split(";") if r.strip()]
        if reasons:
            return reasons
    logger.warning("[agent] verifier returned no valid final verdict")
    # Ambiguous verdicts are treated as "no remediation" to avoid false
    # positives; only an explicit final FAIL line triggers a repair round.
    return []


def _detect_runaway_call(call_freq, threshold=15):
    """Tool name of a call signature repeated >= ``threshold`` times — a real
    runaway loop. Counts IDENTICAL repeated calls (same tool AND args), so a
    legitimate batch of distinct calls to one tool (e.g. creating 18 calendar
    events at once) is NOT flagged. Returns ``None`` when nothing is runaway.

    ``call_freq`` is a Counter keyed by ``"{tool_type}:{content[:120]}"``.
    """
    sig = next((s for s, n in call_freq.items() if n >= threshold), None)
    return sig.split(":", 1)[0] if sig else None


def _tool_failure_signature(tool: str, result: Dict) -> str:
    """Stable key for "the same tool failed the same way".

    Paths and numbers are collapsed so retrying the same broken action at a
    different path still counts as one failure — the exact loop an unwritable
    workspace produces (``write_file .../a/index.html``, then ``.../b/index.html``).
    Without that, every retry looked like a new, legitimate attempt.
    """
    msg = str(
        result.get("error")
        or result.get("output")
        or result.get("stderr")
        or ""
    )
    # Windows absolute paths, then POSIX absolute paths. Keep the POSIX
    # pattern linear: the old nested `(?:...*/)*` form could backtrack
    # catastrophically on adversarial tool output.
    msg = re.sub(r"[A-Za-z]:\\[^\s'\"]*", "<path>", msg)
    msg = re.sub(r"(?<![\w])/[^\s'\"]+", "<path>", msg)
    msg = re.sub(r"\d+", "<n>", msg)
    msg = re.sub(r"\s+", " ", msg).strip().lower()
    return f"{tool}:{msg[:140]}"


def _empty_response_fallback(
    full_response: str,
    round_reasoning: str,
    tool_events: list,
) -> tuple:
    """Return (final_response, sse_chunk_or_none) for the end-of-loop empty-response guard.

    When a thinking model routes all tokens to reasoning_content (leaving
    content=""), full_response is empty but round_reasoning has content.
    The reasoning was already streamed as {thinking:true} chunks. Do not
    persist it as the visible reply; return a neutral fallback instead.

    Returns:
        (final_response: str, chunk: str | None)
            chunk is the SSE string to yield, or None if nothing should be emitted.
    """
    if tool_events:
        return full_response, None
    # A reply that is only <think>…</think> is still empty to the user: the
    # reasoning renders in the thinking panel, and the saved reply would be
    # just "\n". Treat it as empty so the fallback message fires.
    if _strip_think_blocks(full_response).strip():
        return full_response, None
    if round_reasoning.strip():
        # Reasoning was already streamed as thinking chunks. Persist it as the
        # final response (the project's contract) but do not re-emit it as a
        # normal delta.
        return round_reasoning, None
    _error_msg = "The model returned an empty response. Please try again or switch to a different model."
    return _error_msg, sse({"delta": _error_msg})


