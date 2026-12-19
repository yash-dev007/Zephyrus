"""Loopback SSE load check using real sockets and Zephyrus's detached run manager."""
import asyncio
import json
import socket
import statistics
import time

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.responses import StreamingResponse

from src import agent_runs as runs

app = FastAPI()
EXPECTED = [f"data: {i}" for i in range(16)] + ["data: [DONE]"]


@app.get("/stream/{session}")
async def stream(session: int, resume: bool = False):
    async def producer():
        for line in EXPECTED:
            yield line + "\n\n"
            await asyncio.sleep(.003)

    if not resume:
        runs.start(str(session), producer())
    return StreamingResponse(runs.subscribe(str(session)), media_type="text/event-stream")


async def main():
    runs._EVICT_GRACE_S = 1
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        config = uvicorn.Config(app, log_level="error", lifespan="off", access_log=False)
        server = uvicorn.Server(config)
        serving = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            while not server.started:
                if serving.done():
                    await serving
                    raise RuntimeError("server failed")
                await asyncio.sleep(.01)
            durations, samples = [], []
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{sock.getsockname()[1]}",
                                         trust_env=False, timeout=5) as client:
                async def check(index):
                    url = f"/stream/{index}"
                    started = time.perf_counter()
                    if index % 4 == 0:
                        async with client.stream("GET", url) as response:
                            assert await anext(response.aiter_lines()) == EXPECTED[0]
                        url += "?resume=true"
                    response = await client.get(url)
                    response.raise_for_status()
                    assert [line for line in response.text.splitlines() if line] == EXPECTED
                    durations.append((time.perf_counter()-started)*1000)

                start = time.perf_counter()
                while time.perf_counter() - start < 60:
                    base = len(durations)
                    await asyncio.gather(*(check(base+i) for i in range(12)))
                    if time.perf_counter()-start >= 5*(len(samples)+1):
                        metrics = runs.runtime_metrics()
                        samples.append({k: metrics[k] for k in ("retained_runs","buffered_bytes","subscribers")})
                elapsed = time.perf_counter()-start
            await asyncio.sleep(1.5)
            metrics = runs.runtime_metrics()
            assert metrics["retained_runs"] == 0 and metrics["subscribers"] == 0
            assert metrics["counters"]["done"] == len(durations)
            print(json.dumps(dict(seconds=elapsed, sessions=len(durations), resumed=len(durations)//4,
                median_ms=statistics.median(durations), p95_ms=sorted(durations)[(95*len(durations)+99)//100-1],
                samples=samples, final=metrics), indent=2))
        finally:
            server.should_exit = True
            await serving


asyncio.run(main())
