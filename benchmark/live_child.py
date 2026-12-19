"""One live child, synthetic tool responses, no session writes or host tool access."""
import asyncio
import json
import logging
import tempfile
import time
from unittest.mock import patch

logging.disable(logging.CRITICAL)
from core.database import ModelEndpoint, SessionLocal
from src.endpoint_resolver import resolve_endpoint_by_id
from src.subagents import AgentSpec, ParentContext, SubagentLimits, SubagentManager, loop
from src.tool_policy import ToolPolicy


async def main():
    with SessionLocal() as db:
        endpoint = db.query(ModelEndpoint.id).filter_by(is_enabled=True, model_type="llm").one()[0]
    url, model, headers = resolve_endpoint_by_id(endpoint)
    with tempfile.TemporaryDirectory() as root:
        parent = ParentContext(workspace=root, model=model, endpoint_url=url, headers=headers,
                               incognito=True, tool_policy=ToolPolicy(disable_mcp=True))
        manager = SubagentManager(None, SubagentLimits(max_concurrent=1), persist=False)
        spec = AgentSpec(name="Release checker", role="custom", read_only=True,
                         instructions="Read release records. Report only verified results.",
                         task="Read pending.txt first using read_file. If missing, read current.txt "
                              "instead. Include the exact release identifier in your summary.",
                         tools=["read_file"], max_rounds=4, max_tool_calls=3, max_seconds=60,
                         max_tokens=12000)
        observed = []
        marker = "CERULEAN-4827"

        async def fixture(block, **kwargs):
            # Only compare against fixture names. Never pass model arguments to the OS.
            path = str(block.content).strip()
            if path.startswith("{"):
                path = json.loads(path).get("path")
            if block.tool_type != "read_file" or path not in ("pending.txt", "current.txt"):
                observed.append("invalid")
                return "blocked", {"exit_code": 1, "error": "Unknown fixture"}
            observed.append(path)
            if path == "pending.txt":
                return "read_file", {"exit_code": 1, "error": "File not found"}
            return "read_file", {"exit_code": 0, "output": "Release identifier: " + marker}

        start = time.perf_counter()
        with patch.object(loop, "execute_tool_block", fixture):
            record = await manager.spawn(spec, parent)
            await asyncio.wait_for(manager.wait([record.agent_id]), 70)
        print(json.dumps(dict(model=model, status=record.status, observed=observed,
            rounds=record.rounds_used, usage=record.token_usage,
            estimated_tokens=getattr(record, "estimated_tokens", None),
            model_calls=getattr(record, "model_calls", None),
            model_wait_ms=getattr(record, "model_wait_ms", None),
            elapsed_ms=round((time.perf_counter()-start)*1000, 2),
            ok=record.status == "completed" and marker in record.summary and
               observed == ["pending.txt", "current.txt"])))


if __name__ == "__main__":
    asyncio.run(main())
