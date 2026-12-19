"""Docker worker. Only synthetic conversation turns enter this process."""

import asyncio
import json
import logging
from pathlib import PurePosixPath


def fixture_key(workspace, raw_path):
    """Normalize virtual paths without touching the container's filesystem."""
    path = PurePosixPath(raw_path)
    if path.is_absolute() and path.is_relative_to(workspace):
        path = path.relative_to(workspace)
    return str(path)


def fixture_result(files, tool, key):
    if tool == "ls" and key == ".":
        names = sorted({name.split("/")[0] for name in files})
        return {"exit_code": 0, "output": "\n".join(names)}
    value = files.get(key) if tool == "read_file" else None
    if value is None or value == []:
        return {"exit_code": 1, "error": "Unavailable"}
    if isinstance(value, list):
        value = value.pop(0)
    if value.startswith("ERROR:"):
        return {"exit_code": 1, "error": value}
    return {"exit_code": 0, "output": value}


async def answer(messages, files=None):
    import tempfile
    from unittest.mock import patch

    logging.disable(logging.CRITICAL)
    from core.database import ModelEndpoint, SessionLocal
    from src import agent_loop
    from src.agent_loop import stream_agent_loop
    from src.endpoint_resolver import resolve_endpoint_by_id
    from src.subagents.loop import _block_path
    from src.tool_policy import ToolPolicy, known_tool_names

    trace = []
    active = peak = 0

    async def execute(block, *args, **kwargs):
        nonlocal active, peak
        key = fixture_key(workspace, _block_path(block))
        active += 1
        peak = max(peak, active)
        trace.append([block.tool_type, key])
        await asyncio.sleep(0.04)
        active -= 1
        return block.tool_type, fixture_result(files or {}, block.tool_type, key)

    with SessionLocal() as db:
        ep = db.query(ModelEndpoint.id).filter_by(is_enabled=True, model_type="llm").one()[0]
    url, model, headers = resolve_endpoint_by_id(ep)
    result = ""

    blocked = set(known_tool_names()) - {"read_file", "ls"}
    policy = (
        ToolPolicy(disable_mcp=True, hidden_tools=blocked)
        if files
        else ToolPolicy(mode="guide_only", block_all_tool_calls=True, disable_mcp=True)
    )

    async def collect(workspace):
        nonlocal result
        async for chunk in stream_agent_loop(
            url,
            model,
            messages,
            headers=headers,
            workspace=workspace if files else None,
            max_tokens=8192,
            max_rounds=16 if files else 1,
            max_tool_calls=18 if files else 1,
            temperature=0,
            incognito=True,
            relevant_tools={"read_file", "ls"} if files else None,
            tool_policy=policy,
        ):
            if chunk.startswith("event: error"):
                data = next(
                    (
                        json.loads(line[5:])
                        for line in chunk.splitlines()
                        if line.startswith("data:")
                    ),
                    {},
                )
                if data.get("error") == "Model generation stopped: length":
                    raise RuntimeError("generation length limit")
                if str(data.get("error")).startswith("Model generation stopped:"):
                    raise RuntimeError("generation stopped")
                raise RuntimeError(f"provider error {data.get('status')}")
            if chunk.startswith("data: ") and not chunk.startswith("data: [DONE]"):
                event = json.loads(chunk[6:])
                if event.get("type") == "tool_start" and not files:
                    raise RuntimeError("unexpected tool dispatch")
                if event.get("delta") and not event.get("thinking"):
                    result += event["delta"]

    # Synthetic principal has exactly two virtual operations. No real dispatcher.
    with (
        patch.object(agent_loop, "execute_tool_block", execute),
        patch.object(agent_loop, "blocked_tools_for_owner", lambda owner: blocked),
    ):
        async with asyncio.timeout(90):
            with tempfile.TemporaryDirectory() as workspace:
                await collect(workspace)
    print(json.dumps({"model": model, "answer": result.strip(), "trace": trace, "peak": peak}))
