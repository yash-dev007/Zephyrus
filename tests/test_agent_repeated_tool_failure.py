"""Regression: the repeated-tool-failure breaker stops a doomed retry loop.

An unwritable workspace (or any broken path/permission) makes the model retry
the same operation at a different path every round. The existing stall
detector only trips on IDENTICAL repeated calls, so it never fires. This
breaker keys on tool + normalized error (paths/numbers collapsed) and stops
after three identical failures, with a visible, actionable message.
"""

import asyncio
import json

import src.agent_loop as al


def _collect(gen):
    async def _run():
        return [c async for c in gen]
    return asyncio.run(_run())


def _types(chunks):
    out = []
    for c in chunks:
        if c.startswith("data: ") and not c.startswith("data: [DONE]"):
            try:
                out.append(json.loads(c[6:]))
            except Exception:
                pass
    return out


def _tool_call(tool, args):
    return "data: " + json.dumps({
        "type": "tool_calls",
        "calls": [{"name": tool, "arguments": json.dumps(args)}],
    }) + "\n\n"


def _patch_common(monkeypatch, exec_results):
    from unittest.mock import AsyncMock
    monkeypatch.setattr("src.model_context.budget_context_for_model", lambda *a, **kw: 0)
    monkeypatch.setattr("src.llm_core.llm_call_async", AsyncMock(return_value=""))
    monkeypatch.setattr(al, "get_setting", lambda key, default=None: default, raising=False)
    monkeypatch.setattr(al, "get_mcp_manager", lambda: None, raising=False)
    monkeypatch.setattr(al, "estimate_tokens", lambda *a, **k: 10, raising=False)

    calls = {"n": 0}

    async def _fake_exec(block, *a, **k):
        idx = calls["n"]
        calls["n"] += 1
        result = exec_results[min(idx, len(exec_results) - 1)]
        return (block.tool_type, result)

    monkeypatch.setattr(al, "execute_tool_block", _fake_exec, raising=False)


def _run_loop(monkeypatch, *, max_rounds, exec_results, tool="bash"):
    _patch_common(monkeypatch, exec_results)
    round_no = {"n": 0}

    async def _fake_stream(_candidates, messages, **kwargs):
        round_no["n"] += 1
        # Distinct command each round so the stall detector (identical calls)
        # does not fire; only the repeated-failure breaker should trip.
        args = ({"url": f"https://example.org/{round_no['n']}"} if tool == "web_fetch"
                else {"command": f"echo attempt {round_no['n']}"})
        yield _tool_call(tool, args)
        yield "data: [DONE]\n\n"

    monkeypatch.setattr(al, "stream_llm_with_fallback", _fake_stream, raising=False)

    gen = al.stream_agent_loop(
        "https://api.openai.com/v1", "m",
        [{"role": "user", "content": "write the files"}],
        max_rounds=max_rounds,
        relevant_tools={tool},
    )
    return _types(_collect(gen))


def test_repeated_same_error_trips_breaker(monkeypatch):
    # Same failure at a different path each round: paths/numbers normalize to
    # one signature, so the third failure trips the breaker.
    events = _run_loop(
        monkeypatch,
        max_rounds=6,
        exec_results=[
            {"error": "No such file or directory: C:\\work\\index.html", "exit_code": 1}
        ] * 6,
    )

    guard = next(
        (e for e in events if e.get("type") == "loop_breaker_triggered"), None
    )
    assert guard is not None, events
    assert guard["reason"] == "repeated_tool_failure"

    deltas = "".join(e.get("delta", "") for e in events if "delta" in e)
    assert "Stopped after repeated tool failures" in deltas, events
    assert "writable workspace" in deltas, events


def test_success_resets_failure_streak(monkeypatch):
    # fail, fail, success, fail, fail — the success clears the streak, so the
    # breaker must not trip.
    events = _run_loop(
        monkeypatch,
        max_rounds=5,
        exec_results=[
            {"error": "No such file or directory: C:\\work\\a", "exit_code": 1},
            {"error": "No such file or directory: C:\\work\\b", "exit_code": 1},
            {"output": "ok", "exit_code": 0},
            {"error": "No such file or directory: C:\\work\\c", "exit_code": 1},
            {"error": "No such file or directory: C:\\work\\d", "exit_code": 1},
        ],
    )

    assert not any(
        e.get("type") == "loop_breaker_triggered"
        and e.get("reason") == "repeated_tool_failure"
        for e in events
    ), events


def test_policy_denials_do_not_count_as_environment_failures(monkeypatch):
    events = _run_loop(
        monkeypatch,
        max_rounds=4,
        exec_results=[{"blocked": True, "error": "Denied by policy", "exit_code": 1}],
    )
    assert not any(
        e.get("type") == "loop_breaker_triggered"
        and e.get("reason") == "repeated_tool_failure"
        for e in events
    )


def test_web_failure_does_not_blame_workspace(monkeypatch):
    events = _run_loop(monkeypatch, max_rounds=5, tool="web_fetch",
                       exec_results=[{"error": "HTTP 403 Forbidden", "exit_code": 1}])
    text = "".join(e.get("delta", "") for e in events)
    assert "accessible source" in text
    assert "workspace" not in text


def test_wikipedia_denials_end_with_one_answer_and_no_more_tools(monkeypatch):
    denied = {"error": "HTTP 403 Forbidden", "exit_code": 1}
    _patch_common(monkeypatch, [denied] * 3 + [
        {"stdout": "No search results found.", "exit_code": 0},
    ])
    rounds = []
    answer = "Wikipedia denied access (HTTP 403). Search returned no results."

    async def stream(_candidates, messages, **kwargs):
        rounds.append((kwargs.get("tools"), str(messages)))
        if len(rounds) == 1:
            yield _tool_call("web_fetch", {"url": "https://en.wikipedia.org/wiki/Psychology"})
        elif len(rounds) == 2:
            yield "data: " + json.dumps({"type": "tool_calls", "calls": [
                {"name": name, "arguments": json.dumps(args)}
                for name, args in [
                    ("web_fetch", {"url": "https://en.m.wikipedia.org/wiki/Psychology"}),
                    ("web_fetch", {"url": "https://en.wikipedia.org/w/index.php?title=Psychology"}),
                    ("web_search", {"query": "Wikipedia psychology"}),
                ]
            ]}) + "\n\n"
        else:
            yield "data: " + json.dumps({"delta": answer}) + "\n\n"
        yield "data: [DONE]\n\n"

    monkeypatch.setattr(al, "stream_llm_with_fallback", stream)
    events = _types(_collect(al.stream_agent_loop(
        "https://api.openai.com/v1", "m",
        [{"role": "user", "content": "go to wiki pedia website and search about psycoslogy"}],
        max_rounds=5, relevant_tools={"web_fetch", "web_search"},
    )))
    assert len(rounds) == 3
    assert "Do not try URL variants" in rounds[1][1]
    assert rounds[-1][0] is None
    assert "No search results found" in rounds[-1][1]
    assert "Web retries have ended" in rounds[-1][1]
    assert answer in "".join(e.get("delta", "") for e in events)
    assert not any(e.get("type") == "loop_breaker_triggered" for e in events)


def test_coding_loop_recovers_before_breaker_and_restores_read(monkeypatch, tmp_path):
    _patch_common(monkeypatch, [
        {"exit_code": 1, "output": "FAILED (errors=1)"},
        *[{"exit_code": 0, "output": "unchanged source"} for _ in range(3)],
        {"exit_code": 0, "output": "Edited a.py"},
        {"exit_code": 0, "output": "updated source"},
    ])
    # Simulate the authenticated workspace owner from the live trial.
    monkeypatch.setattr(al, "blocked_tools_for_owner", lambda owner: set())
    actions = iter([
        ("bash", {"command": "pytest"}),
        *[("read_file", {"path": "a.py"}) for _ in range(3)],
        ("edit_file", {"path": "a.py", "old_string": "a", "new_string": "b"}),
        ("read_file", {"path": "a.py"}),
    ])
    rounds = []
    original = al.stream_round

    async def capture(ctx, state):
        rounds.append(set(ctx.tool_names_sent))
        async for chunk in original(ctx, state):
            yield chunk

    async def stream(_candidates, messages, **kwargs):
        action = next(actions, None)
        if action:
            yield _tool_call(*action)
        else:
            yield 'data: {"delta": "Updated a.py."}\n\n'
        yield "data: [DONE]\n\n"

    monkeypatch.setattr(al, "stream_round", capture)
    monkeypatch.setattr(al, "stream_llm_with_fallback", stream)
    events = _types(_collect(al.stream_agent_loop(
        "https://api.openai.com/v1", "m",
        [{"role": "user", "content": "Fix a.py and run pytest in this workspace"}],
        workspace=str(tmp_path), max_rounds=8,
    )))
    assert not any(e.get("type") == "loop_breaker_triggered" for e in events)
    assert "read_file" in rounds[3] and "read_file" in rounds[5]
    assert "read_file" not in rounds[4] and "edit_file" in rounds[4]
