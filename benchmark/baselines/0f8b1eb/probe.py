"""Run from a disposable Zephyrus checkout on Windows with PYTHONPATH=."""
import asyncio, ctypes, json, logging, os, platform, sys, tempfile, time
from pathlib import Path
from time import perf_counter as clock
from unittest.mock import patch

os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["AUTH_ENABLED"] = "false"  # disposable, in-process only
from src.subagents import AgentSpec, ParentContext, SubagentLimits, SubagentManager
from src.subagents import loop
from src.tool_policy import ToolPolicy
from src import agent_runs

logging.disable(logging.CRITICAL)
def memory():
    class Info(ctypes.Structure):
        _fields_ = [('size', ctypes.c_ulong), ('faults', ctypes.c_ulong)] + [
            ('field'+str(i), ctypes.c_size_t) for i in range(8)]
    info = Info()
    info.size = ctypes.sizeof(info)
    if not ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(-1), ctypes.byref(info), info.size):
        raise ctypes.WinError()
    return info.field0, info.field1

async def batch(root, mode, width, trial):
    count = 4 if mode == 'delay' else 1
    manager = SubagentManager('probe', limits=SubagentLimits(max_concurrent=width))
    parent = ParentContext(session_id='probe', owner=None, workspace=str(root),
        model='fixture', endpoint_url='https://fixture.invalid', headers={}, tool_policy=ToolPolicy())
    specs = [AgentSpec(name=f'Reader{i}', role='research', task=f'Report marker for task {i}') for i in range(count)]
    calls, starts, first = 0, [], None
    async def model(parent, messages, **kwargs):
        nonlocal calls
        calls += 1
        starts.append(clock()-start)
        if mode == 'delay':
            await asyncio.sleep(.025)
        elif mode == 'retry' and calls == 1:
            raise RuntimeError('injected failure')
        elif calls == 1 or (mode == 'recover' and calls == 2):
            path = 'absent.txt' if mode == 'recover' and calls == 1 else 'marker.txt'
            return '', [dict(name='read_file', arguments=json.dumps(dict(path=path)))], {}
        elif mode != 'retry' and 'ORCHID-731' not in messages[-1]['content']:
            raise AssertionError('missing tool evidence')
        return json.dumps(dict(summary='ORCHID-731', work_completed='fixture', findings=[],
            files_modified=[], recommendations=[], errors=[], remaining_work=[])), [], {}
    with patch.object(loop, '_collect_model', model):
        start = clock()
        records = await manager.spawn_many(specs, parent)
        spawned = clock()
        ids = [r.agent_id for r in records]
        await manager.wait(ids)
        if mode == 'retry':
            first = records[0].status
            await manager.retry(ids[0], parent)
            await manager.wait(ids)
        elapsed = clock()-start
    tools = [[t['tool'], t['exit_code']] for r in records for t in r.tool_calls]
    ok = all(r.status=='completed' and r.summary=='ORCHID-731' for r in records)
    if mode in ('read','recover'):
        ok &= len(tools)==(2 if mode=='recover' else 1) and tools[-1]==['read_file',0]
        if mode=='recover':
            ok &= bool(tools and tools[0][1])
    if mode=='retry':
        ok &= first=='failed' and calls==2
    return dict(mode=mode, width=width, trial=trial, ms=elapsed*1000, spawn_ms=(spawned-start)*1000,
        first_ms=starts[0]*1000 if starts else None, calls=calls, statuses=[r.status for r in records],
        initial=first, tools=tools, ok=ok, errors=[str(r.errors)[:120] for r in records if r.errors])

async def replacement():
    started, closing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    async def stream(i):
        if i == 1:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                closing.set()
                await release.wait()
        yield str(i)
    a = agent_runs.start('race',stream(1))
    await started.wait()
    b = agent_runs.start('race',stream(2))
    await closing.wait()
    await asyncio.sleep(0)
    c = agent_runs.start('race',stream(3))
    await asyncio.wait({c.task}, timeout=1)
    result = dict(second_status=b.status, second_cancelled=b.task.cancelled(),
        third_buffer=list(c.buffer), first_still_closing=not a.task.done())
    release.set()
    await asyncio.gather(a.task, c.task)
    return result

async def main():
    with tempfile.TemporaryDirectory(dir='.') as d:
        root=Path(d).resolve()
        (root/'marker.txt').write_text('ORCHID-731')
        rows=[]
        errors=[]
        asyncio.get_running_loop().set_exception_handler(lambda l,c: errors.append(c.get('message')))
        before=memory()
        start, cpu=clock(), time.process_time()
        for trial in range(int(os.getenv('TRIALS','20'))):
            for mode,width in [('read',1),('recover',1),('retry',1)] + [('delay',w) for w in ([1,4] if trial%2==0 else [4,1])]:
                rows.append(await asyncio.wait_for(batch(root,mode,width,trial),5))
        wall, used=clock()-start,time.process_time()-cpu
        after=memory()
        print(json.dumps(dict(platform=platform.platform(),python=sys.version,logical=os.cpu_count(),
            peak_start_bytes=before[0],rss_start_bytes=before[1],peak_bytes=after[0],rss_end_bytes=after[1],
            wall=wall,cpu=used,loop_errors=errors,rows=rows,race=await asyncio.wait_for(replacement(),3)),indent=2))

asyncio.run(main())

