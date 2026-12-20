"""Direct low-signal reply path for the agent loop.

Greetings and other low-signal first turns skip tool selection and the full
agent prompt. Keeping this path separate makes that bypass explicit.
"""
from __future__ import annotations

import json
import logging
import time
from typing import AsyncGenerator, Optional

from src.model_context import estimate_tokens
from src.settings import get_setting
from src.agent.events import sse
from src.agent.intent import _minimal_zephyrus_general_messages

logger = logging.getLogger(__name__)


async def stream_direct_reply(
    *,
    stream_fn,
    endpoint_url: str,
    model: str,
    headers: Optional[dict],
    fallbacks: Optional[list],
    messages: list,
    last_user: str,
    zephyrus_qwen_finetune_model: bool,
    temperature: float,
    max_tokens: int,
    session_id: Optional[str],
    workload: str,
) -> AsyncGenerator[str, None]:
    logger.info("[agent] direct low-signal reply path for latest=%r", last_user[:80])
    direct_messages = (
        _minimal_zephyrus_general_messages(
            messages,
            include_memory=True,
        )
        if zephyrus_qwen_finetune_model
        else [{"role": "user", "content": last_user}]
    )
    direct_response = ""
    direct_start = time.time()
    direct_actual_model = model
    real_input_tokens = 0
    real_output_tokens = 0
    try:
        async for chunk in stream_fn(
            [(endpoint_url, model, headers)] + list(fallbacks or []),
            direct_messages,
            temperature=temperature,
            max_tokens=min(max_tokens or 128, 128),
            prompt_type=None,
            tools=None,
            timeout=int(get_setting("agent_stream_timeout_seconds", 300) or 300),
            session_id=session_id,
            workload=workload,
        ):
            if chunk.startswith("data: ") and not chunk.startswith("data: [DONE]"):
                try:
                    data = json.loads(chunk[6:])
                except json.JSONDecodeError:
                    yield chunk
                    continue
                if data.get("type") == "usage":
                    usage = data.get("data", {}) or {}
                    direct_actual_model = usage.get("model") or direct_actual_model
                    real_input_tokens += usage.get("input_tokens", 0) or 0
                    real_output_tokens += usage.get("output_tokens", 0) or 0
                    continue
                if data.get("type") == "model_actual":
                    direct_actual_model = data.get("model") or direct_actual_model
                    data["requested_model"] = model
                    yield sse(data)
                    continue
                if data.get("type") == "fallback":
                    direct_actual_model = data.get("answered_by") or direct_actual_model
                    yield chunk
                    continue
                if "delta" in data:
                    if not data.get("thinking"):
                        direct_response += data.get("delta", "")
                    yield chunk
                    continue
                yield chunk
            elif chunk.startswith("event: "):
                yield chunk
    except Exception as _direct_err:
        logger.warning("[agent] direct low-signal path failed: %s", _direct_err)
        fallback = "Hey."
        direct_response += fallback
        yield sse({'delta': fallback})

    if not direct_response.strip():
        fallback = "Hey."
        direct_response = fallback
        yield sse({'delta': fallback})

    duration = time.time() - direct_start
    metrics = {
        "model": direct_actual_model,
        "requested_model": model,
        "input_tokens": real_input_tokens or estimate_tokens(direct_messages),
        "output_tokens": real_output_tokens or max(len(direct_response) // 4, 1),
        "total_time": round(duration, 2),
        "response_time": round(duration, 2),
        "agent_rounds": 0,
        "tool_calls": 0,
        "direct_low_signal": True,
    }
    yield sse({'type': 'metrics', 'data': metrics})
    yield "data: [DONE]\n\n"
    return
