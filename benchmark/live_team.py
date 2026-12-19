"""Six offline-source tasks using live models. No model-generated code is executed."""
import asyncio
import json
import os
from types import SimpleNamespace
import logging
from pathlib import Path
import tempfile
import time
from unittest.mock import patch

logging.disable(logging.CRITICAL)
from core.database import ModelEndpoint, SessionLocal
from src import agent_runs
from src.endpoint_resolver import resolve_endpoint_by_id
from src.subagents import AgentSpec, ParentContext, SubagentLimits, SubagentManager, loop
from src.tool_policy import ToolPolicy

# A task must both read the required sources and return the exact answer.
CASES = [
    ("boundary", {"limits.py": "def allowed(count, capacity):\n    return count <= capacity\n"},
     "An item may enter only when count is strictly below capacity. Give the corrected "
     "Python comparison expression using count and capacity without a return statement.", "count < capacity"),
    ("dedup", {"events.py": "def merge(a,b):\n    return list(dict.fromkeys(a+b))",
               "input.json": '{"a":[7,3,7],"b":[3,9,2]}'},
     "Compute merge(a,b) on the supplied input. Give the resulting integers as CSV without spaces.", "7,3,9,2"),
    ("retry", {"backoff.py": "def wait(i): return min(2 ** i, 15)\n",
               "policy.txt": "After each failed request except the last, wait using its zero-based index."},
     "Six requests all fail. Give the total wait time as an integer in seconds.", "30"),
    ("revision", {"draft.txt": "Draft bulletin D7, March 20: launch in June.",
                  "signed.txt": "Signed bulletin S4, March 17: launch in July."},
     "Drafts have no authority. Give the effective launch month and its source ID as Month-ID.", "July-S4"),
    ("units", {"east.txt": "E3: Completed 1200 jobs in 20 minutes.",
               "west.txt": "W8: Completed 3900 jobs in one hour."},
     "Which site has higher throughput? Give its source ID and the difference in jobs/min as ID:number.", "W8:5"),
    ("timeline", {"a.txt": "A1: Arrival at 09:40 UTC+2.", "b.txt": "B2: Departure at 08:05 UTC."},
     "Give elapsed minutes from arrival to departure, then the two source IDs in time order. "
     "Use CSV without spaces.", "25,A1,B2"),
]


# Separate, previously unscored tasks. Never include the answer in the prompt.
HOLDOUT = [
    ("slice", {"page.py": "def page(items, n): return items[2:n:2]",
               "items.json": '{"items":[3,5,7,11,13,17,19,23,29],"n":8}'},
     "Evaluate page(items,n) on the given input. Return CSV integers without spaces.", "7,13,19"),
    ("cache", {"ttl.py": "def valid(now, saved, ttl): return now - saved <= ttl",
               "spec.txt": "An entry expires exactly ttl seconds after it is saved."},
     "Give only the corrected Python comparison using now, saved, ttl in this order. "
     "Use spaces around each operator.", "now - saved < ttl"),
    ("batches", {"queue.txt": "The queue receives 238 items. 19 items are duplicates and removed.",
                 "worker.txt": "Every worker handles at most 12 items in one wave. There are 4 workers."},
     "How many waves are required and how many items remain for the final wave if earlier waves "
     "are full? Return integer CSV without spaces, waves first.", "5,27"),
    ("ratio", {"alpha.txt": "AX: 8 of 200 submitted jobs failed.",
               "beta.txt": "BY: 18 of 300 submitted jobs failed."},
     "Return the lower failure rate source ID and the difference in percentage points "
     "as ID:integer.", "AX:2"),
    ("offset", {"origin.txt": "P9: Sent 23:45 UTC-3 on April 4.",
                "destination.txt": "Q4: Received 05:20 UTC+2 on April 5."},
     "Return elapsed minutes then source IDs in time order as CSV without spaces.", "35,P9,Q4"),
    ("override", {"rule.txt": "The default retention is 30 days. Internal runs use 14 days.",
                  "notice.txt": "Approved exception X2: internal runs marked audit use 90 days."},
     "For an internal audit run return the effective days and exception ID as days:ID.", "90:X2"),
]


async def main():
    with SessionLocal() as db:
        ep = db.query(ModelEndpoint.id).filter_by(is_enabled=True, model_type="llm").one()[0]
    url, model, headers = resolve_endpoint_by_id(ep)
    selected = HOLDOUT if os.getenv("PROBE_SET") == "holdout" else CASES
    if os.getenv("PROBE_CASES"):
        selected = [c for c in selected if c[0] in os.environ["PROBE_CASES"].split(",")]
    limits = SubagentLimits(max_concurrent=2, global_max_concurrent=2, max_per_call=6)
    manager = SubagentManager("fixture", limits, persist=False)
    with tempfile.TemporaryDirectory() as tmp:
        for _, files, _, _ in selected:
            for name, content in files.items():
                (Path(tmp) / name).write_text(content, encoding="utf-8")
        parent = ParentContext(workspace=tmp, model=model, endpoint_url=url, headers=headers,
                               incognito=True, tool_policy=ToolPolicy(disable_mcp=True))
        allowed = {name for _, files, _, _ in selected for name in files}

        async def read(block, **kwargs):
            name = loop._block_path(block)
            if block.tool_type != "read_file" or name not in allowed:
                return "rejected", {"exit_code": 1, "error": "Unknown fixture"}
            return "read_file", {"exit_code": 0, "output": (Path(tmp) / name).read_text()}

        async def turn():
            specs = [AgentSpec(name=name, role="custom", read_only=True,
                               instructions="Use read_file for each named fixture. Never guess.",
                               task=f"Read {', '.join(files)}. {question} Put only that answer in "
                                    "the summary string of your structured JSON result.",
                               tools=["read_file"], max_rounds=4, max_tool_calls=3,
                               max_seconds=60, max_tokens=12000)
                     for name, files, question, _ in selected]
            records = await manager.spawn_many(specs, parent)
            await manager.wait([r.agent_id for r in records])
            yield "data: [DONE]\\n\\n"

        start = time.perf_counter()
        with patch.object(loop, "execute_tool_block", read):
            run = agent_runs.start("fixture", turn())
            await asyncio.wait_for(run.task, 210)
        rows = []
        for name, files, _, expected in selected:
            record = next(r for r in manager.records.values() if r.name == name)
            seen = {loop._block_path(SimpleNamespace(content=t["command"], tool_type=t["tool"]))
                    for t in record.tool_calls if t["exit_code"] == 0}
            rows.append(dict(case=name, status=record.status, calls=record.model_calls,
                             tools=record.tool_calls_used, sources_ok=seen == set(files),
                             answer_ok=record.summary == expected,
                             answer=record.summary[:120],
                             ok=record.status == "completed" and record.summary == expected
                                and seen == set(files)))
        print(json.dumps(dict(model=model, elapsed_ms=round((time.perf_counter()-start)*1000, 2),
                              status=run.status, cases=rows,
                              budget=agent_runs.runtime_metrics()["retained_turn_budgets"])))


if __name__ == "__main__":
    asyncio.run(main())
