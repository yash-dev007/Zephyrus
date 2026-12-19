"""Live worker executed inside Zephyrus by matrix.py."""

import asyncio
import json
import logging
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core.database import ModelEndpoint, SessionLocal
from src import agent_runs
from src.endpoint_resolver import resolve_endpoint_by_id
from src.subagents import (
    AgentSpec,
    ParentContext,
    SubagentLimits,
    SubagentManager,
    loop,
)
from src.tool_policy import ToolPolicy

logging.disable(logging.CRITICAL)


async def compare(size, cases):
    with SessionLocal() as db:
        ep = db.query(ModelEndpoint.id).filter_by(is_enabled=True, model_type="llm").one()[0]
    url, model, headers = resolve_endpoint_by_id(ep)
    limits = SubagentLimits(max_concurrent=size, global_max_concurrent=size, max_per_call=5)
    manager = SubagentManager("matrix", limits, persist=False)
    groups = [cases[i::size] for i in range(size)]
    files = {k: v for _, sources, *_ in cases for k, v in sources.items()}

    async def read(block, **kwargs):
        key = loop._block_path(block)
        if block.tool_type != "read_file" or key not in files:
            return "rejected", {"exit_code": 1, "error": "Unknown fixture"}
        return "read_file", {"exit_code": 0, "output": files[key]}

    specs = []
    for i, group in enumerate(groups):
        jobs = [
            f"{name}: read {', '.join(sources)}. {question}" for name, sources, question, _ in group
        ]
        specs.append(
            AgentSpec(
                name=f"worker{i}",
                role="custom",
                read_only=True,
                instructions="Use read_file on every assigned source. Never guess.",
                task="\n".join(jobs) + "\nIn your structured result summary string put one "
                "line per task: name=answer, no markdown. Preserve answer formatting.",
                tools=["read_file"],
                max_rounds=16,
                max_tool_calls=16,
                max_seconds=150,
                max_tokens=80000,
            )
        )

    with tempfile.TemporaryDirectory() as tmp:
        for key, value in files.items():
            (Path(tmp) / key).write_text(value)
        parent = ParentContext(
            workspace=tmp,
            model=model,
            endpoint_url=url,
            headers=headers,
            incognito=True,
            tool_policy=ToolPolicy(disable_mcp=True),
        )

        async def turn():
            records = await manager.spawn_many(specs, parent)
            await manager.wait([r.agent_id for r in records])
            yield "data: [DONE]\n\n"

        start = time.perf_counter()
        with patch.object(loop, "execute_tool_block", read):
            run = agent_runs.start("matrix", turn())
            await asyncio.wait_for(run.task, 180)
        rows = {}
        records = {r.name: r for r in manager.records.values()}
        for i, group in enumerate(groups):
            r = records[f"worker{i}"]
            seen = {
                loop._block_path(SimpleNamespace(content=t["command"], tool_type=t["tool"]))
                for t in r.tool_calls
                if t["exit_code"] == 0
            }
            for name, sources, _, expected in group:
                answers = [
                    line.partition("=")[2].strip()
                    for line in r.summary.splitlines()
                    if line.strip().startswith(name + "=")
                ]
                rows[name] = (
                    r.status == "completed" and seen.issuperset(sources) and answers == [expected]
                )
        print(
            json.dumps(
                {
                    "model": model,
                    "agents": size,
                    "cases": rows,
                    "states": [r.status for r in records.values()],
                    "passed": sum(rows.values()),
                    "seconds": round(time.perf_counter() - start, 3),
                    "calls": sum(r.model_calls for r in records.values()),
                    "tools": sum(r.tool_calls_used for r in records.values()),
                }
            )
        )
