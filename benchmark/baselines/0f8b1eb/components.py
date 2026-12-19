"""Offline component measurements, run from the isolated checkout."""
import os, asyncio, json, time, logging
from types import SimpleNamespace
from unittest.mock import patch
os.environ["DATABASE_URL"]="sqlite:///:memory:"
import pytest
from tests import test_agent_final_answer_stream as fixture
import src.context_compactor as cc

logging.disable(logging.CRITICAL)
def capped():
    with pytest.MonkeyPatch.context() as mp:
        fixture._patch_common(mp)
        start=time.perf_counter()
        events,calls=fixture._run_loop(mp)
        elapsed=(time.perf_counter()-start)*1000
        metrics=next(e['data'] for e in events if e.get('type')=='metrics')
        return dict(ms=elapsed,calls=len(calls),tools=len(metrics.get('tool_events',[])),
            usage=metrics['usage_source'],cap=any(e.get('type')=='rounds_exhausted' for e in events),
            final='Here is the summary.' in ''.join(e.get('delta','') for e in events),
            tool_free=calls[-1].get('tools') is None)

async def compact(interleaved):
    msgs=[dict(role='user' if i%2==0 else 'assistant', content=f'MARK{i} '+('x '*1150)) for i in range(8)]
    msgs[0]['content']+='TAIL-CODE'
    msgs.insert(5 if interleaved else 0,dict(role='system',content='RULE'))
    session=SimpleNamespace(history=[SimpleNamespace(**m) for m in msgs])
    seen=[]
    async def summarize(url,model,messages,**kw):
        seen.append(messages[-1]['content'])
        return 'fixture summary'
    with patch.object(cc,'resolve_endpoint',return_value=(None,None,None)), patch.object(cc,'get_context_length',return_value=4096), patch.object(cc,'llm_call_async',summarize):
        start=time.perf_counter()
        result,limit,did=await cc.maybe_compact(session,'fixture','fixture',msgs)
        elapsed=(time.perf_counter()-start)*1000
    return dict(ms=elapsed,compacted=did,before=cc.estimate_tokens(msgs),after=cc.estimate_tokens(result),
        tail_seen='TAIL-CODE' in seen[0],returned=[m['content'][:5] for m in result],
        history=[m.content[:5] for m in session.history])

print(json.dumps(dict(main=[capped() for _ in range(20)],compact=[asyncio.run(compact(False)) for _ in range(20)],
    interleaved=asyncio.run(compact(True))),indent=2))

