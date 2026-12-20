"""Per-round LLM streaming and document streaming for the agent loop."""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Optional

from src.agent.events import sse
from src.agent.text import _strip_doc_model_artifacts
from src.model_context import estimate_tokens

logger = logging.getLogger(__name__)

_DOC_LANGS = frozenset({
    "python", "py", "javascript", "js", "typescript", "ts", "html", "css",
    "json", "yaml", "bash", "sql", "rust", "go", "java", "c", "cpp",
    "markdown", "text",
})


@dataclass
class RoundStreamState:
    round_response: str = ""
    round_reasoning: str = ""
    native_tool_calls: list = field(default_factory=list)
    full_response: str = ""
    first_token_received: bool = False
    time_to_first_token: Optional[float] = None
    actual_model: str = ""
    real_input_tokens: int = 0
    real_output_tokens: int = 0
    last_round_input_tokens: int = 0
    has_real_usage: bool = False
    backend_gen_tps: float = 0
    backend_prefill_tps: float = 0
    doc_acc: str = ""
    doc_opened: bool = False
    doc_last_len: int = 0
    doc_fence_offset: int = 0
    doc_scan_from: int = 0
    stream_failed: bool = False
    round_first_event_logged: bool = False
    round_first_token_logged: bool = False


@dataclass
class RoundStreamContext:
    round_num: int
    model: str
    endpoint_url: str
    messages: list
    temperature: float
    max_tokens: int
    prompt_type: Optional[str]
    all_tool_schemas: list
    tool_names_sent: list
    agent_stream_timeout: int
    session_id: Optional[str]
    workload: str
    candidates: list
    tool_policy: object
    zephyrus_qwen_finetune_model: bool
    zephyrus_doc_stream_create_mode: bool
    zephyrus_doc_finetune_mode: bool
    requested_model: str
    total_start: float
    stream_fn: object


async def stream_round(ctx: RoundStreamContext, state: RoundStreamState):
    """Stream one LLM round and mutate the shared round state."""
    _round_deadline = time.time() + max(ctx.agent_stream_timeout * 4, 1200)
    _round_start = time.time()
    logger.info(
        "[agent-timing] round_start round=%s model=%s endpoint=%s prompt_tokens=%s tools=%s native_tools=%s timeout=%s",
        ctx.round_num,
        ctx.model,
        ctx.endpoint_url,
        estimate_tokens(ctx.messages),
        len(ctx.tool_names_sent),
        bool(ctx.all_tool_schemas),
        ctx.agent_stream_timeout,
    )
    async for chunk in ctx.stream_fn(
        ctx.candidates,
        ctx.messages,
        temperature=ctx.temperature,
        max_tokens=ctx.max_tokens,
        prompt_type=ctx.prompt_type if ctx.round_num == 1 else None,
        tools=ctx.all_tool_schemas if ctx.all_tool_schemas else None,
        tool_choice_none=ctx.zephyrus_doc_finetune_mode,
        timeout=ctx.agent_stream_timeout,
        session_id=ctx.session_id,
        workload=ctx.workload,
    ):
        if not state.round_first_event_logged:
            state.round_first_event_logged = True
            logger.info(
                "[agent-timing] first_event round=%s elapsed=%.3fs kind=%s",
                ctx.round_num,
                time.time() - _round_start,
                "error" if chunk.startswith("event: error") else "data",
            )
        if time.time() > _round_deadline:
            state.stream_failed = True
            logger.warning(
                "[agent-timing] round_deadline round=%s elapsed=%.3fs deadline_s=%s",
                ctx.round_num,
                time.time() - _round_start,
                max(ctx.agent_stream_timeout * 4, 1200),
            )
            break
        # Forward error events from stream_llm to the frontend
        if chunk.startswith("event: error"):
            state.stream_failed = True
            logger.warning(
                "[agent-timing] stream_error round=%s elapsed=%.3fs chunk=%r",
                ctx.round_num,
                time.time() - _round_start,
                chunk[:500],
            )
            yield chunk
            continue
        if chunk.startswith("data: ") and not chunk.startswith("data: [DONE]"):
            try:
                data = json.loads(chunk[6:])
                # IMPORTANT: check type-based events BEFORE "delta" key,
                # because tool_call_delta also has an "arg_delta" field.
                if data.get("type") == "tool_call_delta":
                    if ctx.tool_policy and ctx.tool_policy.blocks(data.get("name")):
                        continue
                    # Stream document content to frontend as AI generates it
                    logger.debug(f"tool_call_delta: name={data.get('name')}, len(arg_delta)={len(data.get('arg_delta', ''))}")
                    state.doc_acc += data.get("arg_delta", "")
                    if not state.doc_opened:
                        tm = re.search(r'"title"\s*:\s*"((?:[^"\\]|\\.)*)"', state.doc_acc)
                        if tm:
                            state.doc_opened = True
                            try:
                                title = json.loads('"' + tm.group(1) + '"')
                            except Exception:
                                title = tm.group(1)
                            lm = re.search(r'"language"\s*:\s*"((?:[^"\\]|\\.)*)"', state.doc_acc)
                            lang = ""
                            if lm:
                                try:
                                    lang = json.loads('"' + lm.group(1) + '"')
                                except Exception:
                                    lang = lm.group(1)
                            logger.info(f"Doc streaming: open title={title!r} lang={lang!r}")
                            yield sse({"type": "doc_stream_open", "title": title, "language": lang})
                    if state.doc_opened:
                        cm = re.search(r'"content"\s*:\s*"', state.doc_acc)
                        if cm:
                            raw = state.doc_acc[cm.end():]
                            raw = re.sub(r'"\s*\}\s*$', '', raw)
                            try:
                                decoded = json.loads('"' + raw + '"')
                            except Exception:
                                try:
                                    decoded = json.loads('"' + raw.rstrip('\\') + '"')
                                except Exception:
                                    decoded = raw.replace('\\n', '\n').replace('\\t', '\t').replace('\\"', '"').replace('\\\\', '\\')
                            if len(decoded) > state.doc_last_len:
                                state.doc_last_len = len(decoded)
                                yield sse({"type": "doc_stream_delta", "content": decoded})
                elif data.get("type") == "tool_calls":
                    state.native_tool_calls = data.get("calls", [])
                    logger.info(f"Agent round {ctx.round_num}: received {len(state.native_tool_calls)} native tool call(s)")
                elif data.get("type") == "usage":
                    u = data.get("data", {})
                    state.actual_model = u.get("model") or state.actual_model
                    round_input = u.get("input_tokens", 0)
                    state.real_input_tokens += round_input
                    state.real_output_tokens += u.get("output_tokens", 0)
                    state.last_round_input_tokens = round_input
                    state.has_real_usage = True
                    # Backend-reported TRUE generation speed (llama.cpp
                    # timings.predicted_per_second) — pure decode, excludes
                    # prefill/network. Preferred over tokens/wall-clock, which
                    # reads low. Keep the last round's value (the gen phase).
                    if u.get("gen_tps"):
                        state.backend_gen_tps = u["gen_tps"]
                    if u.get("prefill_tps"):
                        state.backend_prefill_tps = u["prefill_tps"]
                elif data.get("type") == "fallback":
                    # The selected model failed and another answered; surface
                    # the notice so a misconfigured provider isn't masked.
                    state.actual_model = data.get("answered_by") or state.actual_model
                    logger.warning(f"[agent] round {ctx.round_num} fell back: "
                                   f"{data.get('selected_model')} -> {data.get('answered_by')}")
                    yield chunk
                elif data.get("type") == "model_actual":
                    state.actual_model = data.get("model") or state.actual_model
                    data["ctx.requested_model"] = ctx.requested_model
                    yield sse(data)
                elif "delta" in data:
                    if not state.first_token_received:
                        state.time_to_first_token = time.time() - ctx.total_start
                        state.first_token_received = True
                    if not state.round_first_token_logged:
                        state.round_first_token_logged = True
                        logger.info(
                            "[agent-timing] first_visible_token round=%s elapsed=%.3fs total_elapsed=%.3fs thinking=%s",
                            ctx.round_num,
                            time.time() - _round_start,
                            time.time() - ctx.total_start,
                            bool(data.get("thinking")),
                        )
                    # Keep reasoning deltas in a separate accumulator so
                    # we can echo them back via `reasoning_content` on the
                    # next request (DeepSeek requires this; harmless for
                    # other vendors). Regular content still flows into
                    # state.round_response unchanged.
                    if data.get("thinking"):
                        state.round_reasoning += data["delta"]
                    else:
                        _delta_text = (
                            _strip_doc_model_artifacts(data["delta"])
                            if ctx.zephyrus_qwen_finetune_model
                            else data["delta"]
                        )
                        state.round_response += _delta_text
                        state.full_response += _delta_text
                        data["delta"] = _delta_text
                    if not ctx.zephyrus_qwen_finetune_model or data.get("thinking"):
                        yield sse(data)
                    # Detect text-fence doc streaming. Normal agent prompts
                    # use ```create_document; the doc LoRA streaming path
                    # uses neutral ```document to avoid triggering learned
                    # hidden native tool-call output.
                    if (
                        (ctx.round_num > 1 or ctx.zephyrus_doc_stream_create_mode)
                        and not state.doc_acc
                        and not (ctx.tool_policy and ctx.tool_policy.blocks("create_document"))
                    ):
                        _fence_markers = (
                            ('```document\n', '```documen\n')
                            if ctx.zephyrus_doc_stream_create_mode
                            else ('```create_document\n',)
                        )
                        _fence_marker = None
                        for _mk in _fence_markers:
                            _candidate = _mk[0] if isinstance(_mk, tuple) else _mk
                            if _candidate in state.round_response[state.doc_scan_from:]:
                                _fence_marker = _candidate
                                break
                        # Open a new block if we're not currently inside one
                        # and there's an unstreamed marker in the response.
                        # The marker search starts at the byte after the
                        # last block's closing fence so the SECOND
                        # `create_document` block in the same round gets
                        # detected (previously only the first one was
                        # streamed and the rest were silently dropped).
                        if not state.doc_opened and _fence_marker:
                            _fi = state.round_response.index(_fence_marker, state.doc_scan_from)
                            _fa = state.round_response[_fi + len(_fence_marker):]
                            _fl = _fa.split('\n')
                            if _fl and _fl[0].strip():
                                state.doc_opened = True
                                _ft = _fl[0].strip()
                                _flang = _fl[1].strip() if len(_fl) > 1 and _fl[1].strip().lower() in _DOC_LANGS else ''
                                state.doc_fence_offset = _fi + len(_fence_marker) + len(_fl[0]) + 1
                                if _flang:
                                    state.doc_fence_offset += len(_fl[1]) + 1
                                state.doc_last_len = 0
                                yield sse({"type": "doc_stream_open", "title": _ft, "language": _flang})
                        if state.doc_opened:
                            _rc = state.round_response[state.doc_fence_offset:]
                            _ci = _rc.find('\n```')
                            if _ci >= 0:
                                _rc = _rc[:_ci]
                            if len(_rc) > state.doc_last_len:
                                state.doc_last_len = len(_rc)
                                yield sse({"type": "doc_stream_delta", "content": _rc})
                            # If the closing fence has arrived, finalise
                            # this block and arm detection of the NEXT
                            # one. The model can emit multiple
                            # `create_document` blocks in a single round.
                            if _ci >= 0:
                                state.doc_opened = False
                                state.doc_scan_from = state.doc_fence_offset + _ci + len('\n```')
                                state.doc_fence_offset = 0
                                state.doc_last_len = 0
                elif data.get("error"):
                    state.stream_failed = True
                    err_msg = data.get("error", "unknown")
                    logger.error(f"Agent round {ctx.round_num}: stream error: {err_msg}")
                    yield sse({"delta": chr(10) + chr(10) + "*[Stream error: " + str(err_msg) + "]*"})
            except json.JSONDecodeError:
                if ctx.round_num == 1:
                    yield chunk
        elif chunk.startswith("event: "):
            # Forward error events to frontend as visible text
            yield chunk
        # Intercept [DONE] — don't forward until all rounds finish

    logger.info(
        "[agent-timing] round_stream_done round=%s elapsed=%.3fs text_chars=%s tool_calls=%s first_event=%s first_token=%s",
        ctx.round_num,
        time.time() - _round_start,
        len(state.round_response),
        len(state.native_tool_calls),
        state.round_first_event_logged,
        state.round_first_token_logged,
    )
