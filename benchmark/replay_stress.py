"""Run in a fresh Python process from a checkout with default replay limits."""
import asyncio
import json
import time
from src import agent_runs


async def main():
    start = asyncio.Event()
    count = 100_000

    async def stream():
        yield "ready"
        await start.wait()
        for index in range(count):
            yield str(index).zfill(8) + "x" * 504

    run = agent_runs.start("load", stream())
    stalled = [agent_runs.subscribe("load") for _ in range(16)]
    for sub in stalled:
        assert await anext(sub) == "ready"

    async def consume():
        index = -1
        async for chunk in agent_runs.subscribe("load"):
            if index == -1:
                assert chunk == "ready"
            else:
                assert int(chunk[:8]) == index
            index += 1
        assert index == count

    before = time.perf_counter()
    readers = [asyncio.create_task(consume()) for _ in range(4)]
    start.set()
    await asyncio.wait_for(asyncio.gather(run.task, *readers), 60)
    elapsed = time.perf_counter() - before
    for sub in stalled:
        chunks = [chunk async for chunk in sub]
        assert len(chunks) == 2 and "replay_gap" in chunks[0] and "[DONE]" in chunks[1]
    metrics = agent_runs.runtime_metrics()
    assert metrics["buffered_bytes"] <= metrics["limits"]["bytes_per_run"]
    assert metrics["buffered_events"] <= metrics["limits"]["events_per_run"]
    assert metrics["subscribers"] == 0 and metrics["counters"]["replay_gaps"] == 16
    print(json.dumps(dict(elapsed_seconds=elapsed, payload_bytes=count*512+5,
                          fast_readers=len(readers), stalled_readers=len(stalled), **metrics),
                     indent=2))


asyncio.run(main())
