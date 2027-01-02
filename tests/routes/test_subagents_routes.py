"""Route-level tests for the subagent HTTP API.

These exercise the real FastAPI route functions with a fake session manager and
owner, so owner checks, feature gating, JSON validation, and the
spawn/list/cancel/retry/message paths are covered without a browser.
"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

import routes.chat_routes as chat_routes
import src.subagents.manager as subagent_manager_mod
from src import subagents
from src.subagents import AgentSpec, ParentContext, SubagentManager


class _FakeSession:
    def __init__(self, workspace):
        self.id = "sess-route"
        self.workspace = str(workspace)
        self.model = "test-model"
        self.endpoint_url = "https://llm.example.com/v1/chat/completions"
        self.headers = {}


class _FakeSessionManager:
    def __init__(self, session):
        self._session = session

    def get_session(self, session_id):
        return self._session


def _route(router, path, method="GET"):
    for route in router.routes:
        if getattr(route, "path", "") == path and method in getattr(route, "methods", set()):
            return route.endpoint
    raise AssertionError(f"{method} {path} not registered")


def _request(body=None):
    async def _json():
        if body is None:
            raise ValueError("no body")
        return body

    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(
            auth_manager=SimpleNamespace(get_privileges=lambda user: {}),
        )),
        state=SimpleNamespace(current_user="alice"),
        headers={},
        json=_json,
    )


@pytest.fixture()
def router(tmp_path, monkeypatch):
    subagents.reset_for_tests()
    monkeypatch.setattr("src.subagents.store.SUBAGENTS_PLANS_FILE", str(tmp_path / "plans.json"))
    monkeypatch.setattr("src.subagents.store.SUBAGENTS_STATE_FILE", str(tmp_path / "state.json"))
    session = _FakeSession(tmp_path)
    manager = _FakeSessionManager(session)

    def fake_get_or_create(session_id, parent=None, limits=None, *, persist=False):
        existing = subagents.get_manager(session_id)
        if existing is None:
            existing = SubagentManager(session_id, limits=limits, persist=False)
            subagent_manager_mod._MANAGERS[session_id] = existing
        if parent is not None:
            existing.set_parent(parent)
        return existing

    monkeypatch.setattr(subagents, "get_or_create_manager", fake_get_or_create)
    monkeypatch.setattr(chat_routes, "_verify_session_owner", lambda *a, **k: None)
    monkeypatch.setattr(chat_routes, "effective_user", lambda request: "alice")
    monkeypatch.setattr("src.tool_security.owner_is_admin_or_single_user", lambda user: user == "alice")
    monkeypatch.setattr(chat_routes, "session_manager", manager, raising=False)
    router = chat_routes.setup_chat_routes(
        manager, MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock(),
    )
    yield router, session
    subagents.reset_for_tests()


def test_background_job_summary_is_scoped(router, monkeypatch):
    endpoint = _route(router[0], "/api/chat/{session_id}/background-jobs")
    from src import bg_jobs
    seen = []
    monkeypatch.setattr(bg_jobs, "list_for_session", lambda sid: seen.append(sid) or [
        {"id": "example", "status": "running", "command": "private", "pid": 1},
    ])
    assert endpoint(_request(), "sess-route") == [{"id": "example", "status": "running"}]
    monkeypatch.setattr("src.tool_security.owner_is_admin_or_single_user", lambda _: False)
    with pytest.raises(HTTPException) as denied:
        endpoint(_request(), "sess-route")
    assert denied.value.status_code == 403
    assert seen == ["sess-route"]


def test_list_agents_empty(router):
    router_obj, _session = router
    endpoint = _route(router_obj, "/api/chat/{session_id}/agents")
    result = asyncio.run(endpoint(_request(), "sess-route"))
    assert result["agents"] == []
    assert result["overview"]["total"] == 0


def test_spawn_route_rejects_disabled_feature(router, monkeypatch):
    router_obj, _session = router
    monkeypatch.setattr(chat_routes, "is_feature_enabled", lambda *a, **k: False, raising=False)
    # The route imports is_feature_enabled inside the function from src.settings.
    import src.settings as settings_mod
    monkeypatch.setattr(settings_mod, "is_feature_enabled", lambda *a, **k: False)
    endpoint = _route(router_obj, "/api/chat/{session_id}/agents/spawn", "POST")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(endpoint(_request({"agents": [{"name": "A", "task": "t"}]}), "sess-route"))
    assert exc.value.status_code == 403


def test_spawn_route_rejects_missing_workspace(router, monkeypatch):
    router_obj, session = router
    session.workspace = ""
    import src.settings as settings_mod
    monkeypatch.setattr(settings_mod, "is_feature_enabled", lambda *a, **k: True)
    endpoint = _route(router_obj, "/api/chat/{session_id}/agents/spawn", "POST")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(endpoint(_request({"agents": [{"name": "A", "task": "t"}]}), "sess-route"))
    assert exc.value.status_code == 400


def test_saved_workspace_rechecks_admin_access(router, monkeypatch):
    router_obj, _ = router
    monkeypatch.setattr("src.settings.is_feature_enabled", lambda *a, **k: True)
    monkeypatch.setattr("src.tool_security.owner_is_admin_or_single_user", lambda _: False)
    endpoint = _route(router_obj, "/api/chat/{session_id}/agents/spawn", "POST")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(endpoint(_request({"agents": [{"name": "A", "task": "t"}]}), "sess-route"))
    assert exc.value.status_code in (400, 403)


def test_spawn_list_and_control_routes(router, monkeypatch):
    router_obj, _session = router
    import src.settings as settings_mod
    monkeypatch.setattr(settings_mod, "is_feature_enabled", lambda *a, **k: True)

    async def slow(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        await asyncio.sleep(10)
        return ("", [], {})

    import src.subagents.loop as subagent_loop
    monkeypatch.setattr(subagent_loop, "_collect_model", slow)

    spawn = _route(router_obj, "/api/chat/{session_id}/agents/spawn", "POST")
    listing = _route(router_obj, "/api/chat/{session_id}/agents")
    get_one = _route(router_obj, "/api/chat/{session_id}/agents/{agent_id}")
    message = _route(router_obj, "/api/chat/{session_id}/agents/{agent_id}/message", "POST")
    cancel = _route(router_obj, "/api/chat/{session_id}/agents/{agent_id}/cancel", "POST")
    retry = _route(router_obj, "/api/chat/{session_id}/agents/{agent_id}/retry", "POST")

    async def scenario():
        assert (await listing(_request(), "sess-route"))["agents"] == []
        created = await spawn(
            _request({"agents": [{"name": "A", "role": "research", "task": "t"}]}),
            "sess-route",
        )
        agent_id = created["agents"][0]["agent_id"]

        listed = await listing(_request(), "sess-route")
        assert any(agent["agent_id"] == agent_id for agent in listed["agents"])

        assert (await get_one(_request(), "sess-route", agent_id))["agent_id"] == agent_id

        sent = await message(_request({"instruction": "focus"}), "sess-route", agent_id)
        assert sent["pending_instructions"] == ["focus"]
        compact = await listing(_request(), "sess-route", compact=True)
        card, = compact["agents"]
        assert (card["agent_id"], card["name"], card["task"]) == (agent_id, "A", "t")
        assert not {"instructions", "pending_instructions", "context", "logs", "output"} & card.keys()

        cancelled = await cancel(_request(), "sess-route", agent_id)
        assert cancelled["status"] == "cancelled"

        manager = subagents.get_manager("sess-route")
        manager.parent = None  # restored session
        retried = await retry(_request(), "sess-route", agent_id)
        assert retried["status"] in ("pending", "running", "completed")

    asyncio.run(scenario())


def test_plan_propose_edit_approve(router, monkeypatch):
    router_obj, _session = router
    import src.settings as settings_mod
    import src.subagents.loop as subagent_loop
    import src.subagents.tools as subagent_tools
    from src.subagents.tools import handle_propose_plan

    monkeypatch.setattr(settings_mod, "is_feature_enabled", lambda *a, **k: True)
    monkeypatch.setattr(subagent_tools, "is_feature_enabled", lambda *a, **k: True)

    async def fake(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        return (json.dumps({
            "summary": "done", "work_completed": "", "findings": [],
            "files_modified": [], "recommendations": [], "errors": [],
            "remaining_work": [],
        }), [], {})

    monkeypatch.setattr(subagent_loop, "_collect_model", fake)
    ctx = {
        "session_id": "sess-route",
        "owner": "alice",
        "workspace": _session.workspace,
        "model": "m",
        "endpoint_url": "u",
        "headers": {},
        "tool_policy": None,
    }
    proposed = asyncio.run(handle_propose_plan(json.dumps({
        "title": "Plan",
        "tasks": [
            {"id": "a", "title": "A", "role": "research"},
            {"id": "b", "title": "B", "role": "research", "depends_on": ["a"]},
        ],
    }), ctx))
    plan_id = proposed["plan"]["plan_id"]

    update = _route(router_obj, "/api/chat/{session_id}/plans/{plan_id}", "PUT")
    updated = asyncio.run(update(_request({
        "title": "Plan 2",
        "tasks": [
            {"id": "a", "title": "A2", "role": "research"},
            {"id": "b", "title": "B", "role": "research", "depends_on": ["a"]},
        ],
    }), "sess-route", plan_id))
    assert updated["title"] == "Plan 2"

    approve = _route(router_obj, "/api/chat/{session_id}/plans/{plan_id}/approve", "POST")
    approved = asyncio.run(approve(_request(), "sess-route", plan_id))
    assert approved["plan"]["status"] == "running"
    assert len(approved["agents"]) == 2


def test_plan_reject(router, monkeypatch):
    router_obj, _session = router
    import src.settings as settings_mod
    import src.subagents.tools as subagent_tools
    from src.subagents.tools import handle_propose_plan

    monkeypatch.setattr(settings_mod, "is_feature_enabled", lambda *a, **k: True)
    monkeypatch.setattr(subagent_tools, "is_feature_enabled", lambda *a, **k: True)
    ctx = {
        "session_id": "sess-route",
        "owner": "alice",
        "workspace": _session.workspace,
        "model": "m",
        "endpoint_url": "u",
        "headers": {},
        "tool_policy": None,
    }
    proposed = asyncio.run(handle_propose_plan(json.dumps({
        "title": "Plan",
        "tasks": [{"id": "a", "title": "A", "role": "research"}],
    }), ctx))
    plan_id = proposed["plan"]["plan_id"]
    reject = _route(router_obj, "/api/chat/{session_id}/plans/{plan_id}/reject", "POST")
    rejected = asyncio.run(reject(_request(), "sess-route", plan_id))
    assert rejected["status"] == "rejected"


def test_history_routes(router, tmp_path):
    router_obj, _session = router
    from src.subagents import store

    store.reset_for_tests(str(tmp_path / "state.json"))
    store.save_record("sess-history", {
        "agent_id": "a1",
        "owner": "alice",
        "status": "completed",
        "task": "history task",
        "token_usage": {"input_tokens": 10},
        "created_at": 1,
    })
    history = _route(router_obj, "/api/subagents/history")
    data = asyncio.run(history(_request()))
    assert any(session["session_id"] == "sess-history" for session in data["sessions"])

    session = _route(router_obj, "/api/subagents/history/{session_id}")
    data = asyncio.run(session(_request(), "sess-history"))
    assert data["agents"][0]["agent_id"] == "a1"
    store.reset_for_tests()


def test_sandbox_usage_route(router):
    router_obj, _session = router
    from src.subagents.state import AgentRecord

    manager = subagents.get_or_create_manager("sess-route", persist=False)
    manager.records["a1"] = AgentRecord(
        agent_id="a1", name="A", role="coding", task="t",
        sandbox_provider="local", sandbox_id="local-1", sandbox_status="staged",
    )
    endpoint = _route(router_obj, "/api/chat/{session_id}/agents/{agent_id}/sandbox")
    data = asyncio.run(endpoint(_request(), "sess-route", "a1"))
    assert data["provider"] == "local"
    assert data["usage"]["available"] is False


def test_agent_route_owner_check(router, monkeypatch):
    router_obj, _session = router
    monkeypatch.setattr(
        chat_routes, "_verify_session_owner",
        lambda *a, **k: (_ for _ in ()).throw(HTTPException(403, "forbidden")),
    )
    endpoint = _route(router_obj, "/api/chat/{session_id}/agents")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(endpoint(_request(), "sess-route"))
    assert exc.value.status_code == 403


@pytest.mark.parametrize("route", ["plans/{plan_id}/approve", "agents/{agent_id}/retry"])
@pytest.mark.parametrize("revoked", ["feature", "can_use_agent", "can_use_bash"])
def test_execution_rechecks_permissions(router, monkeypatch, route, revoked):
    router_obj, _ = router
    monkeypatch.setattr("src.settings.is_feature_enabled", lambda *a: revoked != "feature")
    request = _request()
    request.app.state.auth_manager.get_privileges = lambda user: {revoked: False}
    endpoint = _route(router_obj, "/api/chat/{session_id}/" + route, "POST")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(endpoint(request, "sess-route", "a1"))
    assert exc.value.status_code == 403


def test_panel_uses_current_folder_before_first_message(router, tmp_path, monkeypatch):
    router_obj, session = router
    session.workspace = ""
    monkeypatch.setattr("src.settings.is_feature_enabled", lambda *a: True)
    monkeypatch.setattr("src.tool_security.owner_is_admin_or_single_user", lambda _: True)
    monkeypatch.setattr(chat_routes, "get_current_user", lambda request: "alice")
    monkeypatch.setattr(chat_routes, "SessionLocal", MagicMock())
    spawn = _route(router_obj, "/api/chat/{session_id}/agents/spawn", "POST")
    selected = tmp_path / "new folder"
    selected.mkdir()

    async def fake(*args, **kwargs):
        return json.dumps({"summary": "ok"}), [], {}

    monkeypatch.setattr("src.subagents.loop._collect_model", fake)

    async def scenario():
        for path in (tmp_path, selected):
            result = await spawn(_request({
                "workspace": str(path), "incognito": True,
                "agents": [{"name": "A", "role": "research", "task": "Summarize"}],
            }), "sess-route")
            agent = result["agents"][0]
            assert agent["project_workspace"] == session.workspace == str(path.resolve())
            assert agent["incognito"] is True
            await subagents.get_manager("sess-route").wait([agent["agent_id"]])
        for path in ("", str(tmp_path / "missing")):
            with pytest.raises(HTTPException) as error:
                await spawn(_request({"workspace": path, "agents": [{"name": "A", "task": "read"}]}),
                            "sess-route")
            assert error.value.status_code == 400
        assert len(subagents.get_manager("sess-route").records) == 2

    asyncio.run(scenario())


def test_spawn_parent_includes_allowlisted_provider_fallbacks(router, monkeypatch):
    router_obj, _session = router
    import src.endpoint_resolver as endpoint_resolver

    monkeypatch.setattr("src.settings.is_feature_enabled", lambda *a: True)
    monkeypatch.setattr(
        chat_routes, "_allowed_models_for_request",
        lambda request: {"test-model", "backup"},
    )
    monkeypatch.setattr(
        endpoint_resolver, "resolve_chat_fallback_candidates",
        lambda owner=None: [
            ("https://backup.example/v1/chat/completions", "backup", {"Authorization": "Bearer b"}),
            ("https://forbidden.example/v1/chat/completions", "forbidden", {}),
        ],
    )

    async def fake(*args, **kwargs):
        return json.dumps({"summary": "ok"}), [], {}

    monkeypatch.setattr("src.subagents.loop._collect_model", fake)
    spawn = _route(router_obj, "/api/chat/{session_id}/agents/spawn", "POST")

    async def scenario():
        result = await spawn(_request({
            "agents": [{"name": "A", "role": "research", "task": "Summarize"}],
        }), "sess-route")
        manager = subagents.get_manager("sess-route")
        await manager.wait([result["agents"][0]["agent_id"]])
        return manager.parent

    parent = asyncio.run(scenario())
    assert parent.fallbacks == (
        ("https://backup.example/v1/chat/completions", "backup", {"Authorization": "Bearer b"}),
    )
