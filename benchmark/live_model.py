"""Run via docker exec -i ... python - with synthetic prompts, no sessions."""
import asyncio
import json
import logging
import time
from unittest.mock import patch

logging.disable(logging.CRITICAL)
from core.database import ModelEndpoint, SessionLocal
from src import llm_core
from src.agent_loop import stream_agent_loop
from src.endpoint_resolver import resolve_endpoint_by_id
from src.tool_policy import ToolPolicy

CASES = [
    ("arithmetic", "Compute 37*19 minus 48. Reply with only the integer.", "655"),
    ("code_trace", "What does this Python print? Reply only with the printed value.\n"
     "x = [4, 1, 4, 2, 8]\nprint(sum(set(x[1:])) - x.count(4))", "13"),
    ("extract", "Reply only with the order ID of the most recent PAID transaction. "
     "12:05 Q-51 PAID, 12:08 Q-82 VOID, 11:57 Q-12 PAID.", "Q-51"),
    ("dependencies", "Jobs A takes 3s, B takes 4s after A, C takes 6s after A, D takes 2s "
     "after B and C. Unlimited workers. Return only the minimum total seconds as an integer.", "11"),
    ("context", "Project label is Juniper. " + "Archived label was Birch. " * 70 +
     "The current project label was updated to Hazel. Return only the current label.", "Hazel"),
    ("structured", "Return only a JSON array of the distinct odd values in ascending order "
     "from [8,9,7,3,7,0,-1,4]. No markdown.", [-1, 3, 7, 9]),
]


async def run_case(endpoint, case):
    name, prompt, expected = case
    url, model, headers = endpoint
    row = dict(case=name, ok=False, streams=0, tool_starts=0, outcome="incomplete")
    original = llm_core.stream_llm

    async def counted(*args, **kwargs):
        row["streams"] += 1
        async for part in original(*args, **kwargs):
            yield part

    start = time.perf_counter()
    answer = ""
    try:
        with patch.object(llm_core, "stream_llm", counted):
            async with asyncio.timeout(60):
                async for chunk in stream_agent_loop(
                    url, model, [{"role": "user", "content": prompt}], headers=headers,
                    max_tokens=768, max_rounds=1, max_tool_calls=1, temperature=0,
                    tool_policy=ToolPolicy(mode="guide_only", block_all_tool_calls=True,
                                           disable_mcp=True), incognito=True,
                ):
                    if chunk.startswith("event: error"):
                        row["outcome"] = "provider_error"
                        for line in chunk.splitlines():
                            if line.startswith("data:"):
                                row["status"] = json.loads(line[5:]).get("status")
                        break
                    if not chunk.startswith("data: ") or chunk.startswith("data: [DONE]"):
                        continue
                    event = json.loads(chunk[6:])
                    if event.get("type") == "tool_start":
                        row["tool_starts"] += 1
                    if event.get("type") == "metrics":
                        metrics = event["data"]
                        for key in ("usage_source", "input_tokens", "output_tokens",
                                    "time_to_first_token", "context_percent"):
                            row[key] = metrics.get(key)
                    if event.get("delta") and not event.get("thinking"):
                        row.setdefault("first_visible_ms", round((time.perf_counter()-start)*1000, 2))
                        answer += event["delta"]
        if row["outcome"] != "provider_error" and answer.strip():
            actual = answer.strip()
            if isinstance(expected, list):
                try:
                    actual = json.loads(actual)
                except ValueError:
                    actual = None
            row["ok"] = actual == expected and row["tool_starts"] == 0 and row["streams"] > 0
            row["outcome"] = "pass" if row["ok"] else "mismatch"
    except TimeoutError:
        row["outcome"] = "timeout"
    except Exception as exc:
        row["outcome"] = type(exc).__name__
    row["elapsed_ms"] = round((time.perf_counter()-start)*1000, 2)
    return row


async def main():
    with SessionLocal() as db:
        ep_id = db.query(ModelEndpoint.id).filter_by(is_enabled=True, model_type="llm").one()[0]
    endpoint = resolve_endpoint_by_id(ep_id)
    if not endpoint:
        raise RuntimeError("No enabled chat endpoint")
    for case in CASES:
        result = await run_case(endpoint, case)
        print(json.dumps(dict(model=endpoint[1], **result)), flush=True)
        if result["outcome"] not in {"pass", "mismatch", "incomplete"}:
            break


if __name__ == "__main__":
    asyncio.run(main())
