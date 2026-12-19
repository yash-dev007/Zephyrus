"""Run with python -m benchmark.restart_probe from a disposable checkout."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


async def worker(path, stage):
    os.environ["DATABASE_URL"] = "sqlite:///:memory:"
    os.environ["AUTH_ENABLED"] = "false"
    from src.subagents import AgentSpec, ParentContext, get_or_create_manager, loop, store
    from src.tool_policy import ToolPolicy

    root = Path(path)
    store.SUBAGENTS_STATE_FILE = str(root / "checkpoint.json")
    parent = ParentContext(owner="fixture", workspace=path, session_id="restart",
                           endpoint_url="fixture", model="fixture", tool_policy=ToolPolicy())
    manager = get_or_create_manager("restart", parent, persist=True)
    marker = "SAPPHIRE-715"
    calls = 0

    async def scripted(parent, messages, **kwargs):
        nonlocal calls
        calls += 1
        if stage == "interrupt":
            if calls == 1:
                return "", [{"name": "read_file", "arguments": '{"path":"fixture.txt"}'}], {}
            assert marker in messages[-1]["content"]
            os._exit(37)  # Only the disposable worker, with no Python cleanup.
        evidence = [m for m in messages if marker in m.get("content", "")]
        assert evidence and evidence[0]["metadata"]["trusted"] is False
        return json.dumps({"summary": marker}), [], {"input_tokens": 90, "output_tokens": 9}

    loop._collect_model = scripted
    if stage == "interrupt":
        (root / "fixture.txt").write_text(marker)
        record = await manager.spawn(AgentSpec(name="reader", role="research", task="Get marker",
                                               max_tokens=9000, max_rounds=4, max_tool_calls=2))
        await manager.wait([record.agent_id])
        raise AssertionError("Worker never reached the intended crash point")

    record = manager.records["a1"]
    assert record.status == "interrupted"
    assert (record.max_tokens, record.max_rounds, record.max_tool_calls) == (9000, 4, 2)
    assert len(record.tool_calls) == 1 and record.tool_calls[0]["exit_code"] == 0
    await manager.retry("a1", parent)
    await manager.wait(["a1"])
    assert record.status == "completed" and record.summary == marker
    assert calls == 1 and record.tool_calls_used == 0
    assert store.load_session("restart")[0]["status"] == "completed"
    print(json.dumps(dict(restored="interrupted", final=record.status, previous_reads=1,
                          repeated_reads=record.tool_calls_used, limits_preserved=True,
                          evidence_untrusted=True, resumed_calls=calls)))


def main():
    with tempfile.TemporaryDirectory() as path:
        for stage, expected in [("interrupt", 37), ("resume", 0)]:
            result = subprocess.run([sys.executable, "-m", "benchmark.restart_probe", path, stage],
                                    timeout=45)
            if result.returncode != expected:
                raise RuntimeError(f"{stage} worker returned {result.returncode}")


if __name__ == "__main__":
    if len(sys.argv) == 1:
        main()
    else:
        asyncio.run(worker(*sys.argv[1:]))
