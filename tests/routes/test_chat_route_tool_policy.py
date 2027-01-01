"""Route-level tool-policy behavior tests for POST /api/chat_stream.

The disabled-tools computation lives INLINE in ``chat_stream``
(routes/chat_routes.py:873-995) — there is no ``_build_disabled_tools``
helper to import. These tests therefore drive the REAL route endpoint
with stubbed collaborators and capture what it propagates to the
mocked ``stream_agent_loop``: ``disabled_tools`` / ``tool_policy`` /
``forced_tools`` / ``owner``.

TDD status: every test below PASSES on current code (the route logic is
already correct); they pin the behavior so Teams A/B cannot regress it.
Bugs that need prod fixes live in tests/test_chat_privilege_matrix.py
as ``xfail`` markers.

Two AST substring checks are kept as smoke only — they are not the
assertion core.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.tool_policy import WEB_TOOL_NAMES

import routes.chat_routes as chat_routes
import routes.session_routes as session_routes  # noqa: F401  (kept: ownership seam lives here)
import routes.chat_helpers as chat_helpers_mod
import src.settings as settings_mod


# ── Smoke guards (substring only; behavior is pinned below) ──────────

def test_allow_bash_reads_from_body_as_fallback_smoke():
    """chat_stream must read allow_bash from the JSON body, not just form_data."""
    from pathlib import Path

    source = (Path(__file__).resolve().parents[2] / "routes" / "chat_routes.py").read_text(encoding="utf-8")
    assert 'form_data.get("allow_bash") or (body or {}).get("allow_bash")' in source


def test_disabled_tools_respects_missing_vs_explicit_toggles_smoke():
    """Bash defers to privileges when unset; web is explicit per-turn opt-in."""
    from pathlib import Path

    source = (Path(__file__).resolve().parents[2] / "routes" / "chat_routes.py").read_text(encoding="utf-8")
    assert "allow_bash is not None" in source
    assert "web_search_enabled_for_turn(allow_web_search, use_web)" in source


# ── Harness: drive the real chat_stream endpoint ─────────────────────

class _FakeSession:
    def __init__(self, model="test-model", name="Test"):
        self.id = "sess-x"
        self.model = model
        self.name = name
        self.endpoint_url = "https://llm.example.com/v1/chat/completions"
        self.headers = {}
        self.history = []

    def add_message(self, message):
        self.history.append(message)


class _FakeSessionManager:
    def __init__(self, sess):
        self._sess = sess
        self.saved = 0

    def get_session(self, session_id):
        return self._sess

    def save_sessions(self):
        self.saved += 1


class _ChainQuery:
    """Chainable stand-in for the SQLAlchemy queries in the active-doc block."""

    def filter(self, *args, **kwargs):
        return self

    def order_by(self, *args, **kwargs):
        return self

    def first(self):
        return None

    def all(self):
        return []


class _DocDB:
    def query(self, *args, **kwargs):
        return _ChainQuery()

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass

    def expunge(self, *args):
        pass


class _CountDB:
    """Fake for the daily-cap count query inside _enforce_chat_privileges."""

    def __init__(self, count):
        self._count = count

    def query(self, *args, **kwargs):
        return self

    def join(self, *args, **kwargs):
        return self

    def filter(self, *args, **kwargs):
        return self

    def count(self):
        return self._count

    def close(self):
        pass


def _make_ctx(user="alice"):
    return SimpleNamespace(
        messages=[{"role": "user", "content": "hello"}],
        preprocessed=SimpleNamespace(attachment_meta=None),
        auto_opened_docs=[],
        rag_sources=[],
        web_sources=None,
        used_memories=None,
        preset=SimpleNamespace(temperature=0.2, max_tokens=64, character_name=""),
        context_length=8000,
        context_trimmed=False,
        was_compacted=False,
        uploaded_files=[],
        user=user,
        uprefs={},
    )


def _route_endpoint(router, path, method="POST"):
    for route in router.routes:
        if getattr(route, "path", "") == path and method in getattr(route, "methods", set()):
            return route.endpoint
    raise AssertionError(f"{method} {path} route not registered")


def drive_chat_stream(
    monkeypatch,
    form_fields,
    *,
    json_body=None,
    privs=None,
    cap_count=0,
    session_id="sess-matrix",
    global_disabled=None,
    session=None,
    agent_reply=None,
    context_options=None,
    processor=None,
    memory_command=None,
    post_tasks=None,
    prior_mode="chat",
    real_intent=False,
    real_followup=False,
    non_streaming=False,
    rounds=30,
):
    """Call the REAL chat_stream route; capture stream_agent_loop kwargs.

    Returns (captured_kwargs, fallback_kwargs, chunks).
    ``captured_kwargs`` is empty when the agent loop was not reached
    (e.g. can_use_agent=False downgrades to the direct-chat branch).
    """
    privs = {"allowed_models": [], "max_messages_per_day": 0} if privs is None else privs
    captured = {}
    fallback_captured = {}

    async def _empty_gen():
        if agent_reply:
            import json
            yield "data: " + json.dumps({"delta": agent_reply}) + "\n\n"
        yield "data: [DONE]\n\n"

    def fake_agent_loop(*args, **kwargs):
        captured.update(kwargs)
        return _empty_gen()

    def fake_fallback(*args, **kwargs):
        fallback_captured.update(kwargs)
        return _empty_gen()

    async def fake_build_ctx(*args, **kwargs):
        if context_options is not None:
            context_options.update(kwargs)
        ctx = _make_ctx()
        if processor is not None:
            _, _, ctx.web_sources = processor.build_context_preface(
                kwargs["message"], args[0], use_web=kwargs["use_web"],
                use_memory=False, use_rag=False, time_filter=kwargs["time_filter"],
            )
        return ctx

    fields = dict(form_fields)
    fields.setdefault("message", "hello world")
    fields.setdefault("session", session_id)
    fields.setdefault("mode", "agent")
    headers = {} if json_body is None else {"content-type": "application/json"}

    async def fake_form():
        return dict(fields)

    async def fake_json():
        return json_body

    auth_manager = SimpleNamespace(get_privileges=lambda user: dict(privs))
    request = SimpleNamespace(
        headers=headers,
        state=SimpleNamespace(current_user="alice"),
        app=SimpleNamespace(state=SimpleNamespace(auth_manager=auth_manager)),
        form=fake_form,
        json=fake_json,
    )

    if global_disabled is None:
        monkeypatch.setattr(settings_mod, "get_setting", lambda key, default=None: default)
    else:
        table = {
            "disabled_tools": list(global_disabled),
            "agent_max_tool_calls": 0,
            "agent_max_rounds": rounds,
        }
        monkeypatch.setattr(settings_mod, "get_setting", lambda key, default=None: table.get(key, default))

    monkeypatch.setattr(chat_routes, "_verify_session_owner", lambda request, sid, session_manager=None: None)
    monkeypatch.setattr(chat_routes, "_clear_orphaned_session_endpoint", lambda sess, owner=None: False)
    monkeypatch.setattr(chat_routes, "_recover_empty_session_model", lambda sess, sid, owner=None: False)
    monkeypatch.setattr(chat_routes, "resolve_session_auth", lambda sess, sid, owner=None: None)
    monkeypatch.setattr(chat_routes, "coerce_message_and_session",
                        lambda body, message, session, sm, allow_empty=False: ((message or "hello"), (session or session_id)))
    monkeypatch.setattr(chat_routes, "build_chat_context", fake_build_ctx)
    if not real_intent:
        monkeypatch.setattr(chat_routes, "_classify_tool_intent", lambda message: None)
    if not real_followup:
        monkeypatch.setattr(chat_routes, "_is_contextual_web_followup", lambda message, sess: False)
    monkeypatch.setattr(chat_routes, "_ensure_current_request_is_latest_user", lambda messages, current: messages)
    monkeypatch.setattr(chat_routes, "_is_image_generation_session", lambda sess, owner=None: False)
    monkeypatch.setattr(chat_routes, "get_session_mode", lambda sid: prior_mode)
    monkeypatch.setattr(chat_routes, "set_session_mode", lambda sid, mode: None)
    monkeypatch.setattr(chat_routes, "_owner_session_filter", lambda query, user: query)
    monkeypatch.setattr(chat_routes, "SessionLocal", lambda: _DocDB())
    monkeypatch.setattr(chat_routes, "stream_agent_loop", fake_agent_loop)
    monkeypatch.setattr(chat_routes, "stream_llm_with_fallback", fake_fallback)
    monkeypatch.setattr(chat_routes, "save_assistant_response", lambda *a, **k: "msg-1")
    monkeypatch.setattr(chat_routes, "run_post_response_tasks", post_tasks or (lambda *a, **k: None))
    monkeypatch.setattr(chat_helpers_mod, "effective_user", lambda request: "alice")
    monkeypatch.setattr(chat_helpers_mod, "SessionLocal", lambda: _CountDB(cap_count))
    monkeypatch.setattr(chat_routes, "effective_user", lambda request: "alice")

    research_handler = MagicMock()
    research_handler.get_sources.return_value = None
    research_handler.get_raw_findings.return_value = None

    async def _no_memory(sess, message, owner=None):
        return None

    chat_handler = SimpleNamespace(handle_memory_command=memory_command or _no_memory)

    router = chat_routes.setup_chat_routes(
        _FakeSessionManager(session or _FakeSession()),
        chat_handler,
        MagicMock(),
        MagicMock(),
        research_handler,
        MagicMock(),
    )
    if non_streaming:
        from unittest.mock import AsyncMock
        monkeypatch.setattr(chat_routes, "llm_call_async", AsyncMock(return_value="ok"))
        monkeypatch.setattr("core.database.update_session_last_accessed", lambda sid: None)
        endpoint = _route_endpoint(router, "/api/chat")
        return asyncio.run(endpoint(request, chat_routes.ChatRequest(**fields)))
    endpoint = _route_endpoint(router, "/api/chat_stream")

    async def _run():
        resp = await endpoint(request)
        chunks = []
        async for chunk in resp.body_iterator:
            chunks.append(chunk if isinstance(chunk, str) else chunk.decode())
        return chunks

    chunks = asyncio.run(asyncio.wait_for(_run(), timeout=20))
    return captured, fallback_captured, chunks, research_handler


@pytest.mark.parametrize("topic,allowed,expected", [
    ("Ada Lovelace", True, True),
    ("Ada Lovelace", False, False),
    ("alice@example.com", True, False),
])
def test_non_streaming_site_search(monkeypatch, topic, allowed, expected):
    options = {}
    drive_chat_stream(monkeypatch, {
        "message": f"Search Wikipedia for {topic}", "use_web": True, "allow_web_search": allowed,
    }, context_options=options, real_intent=True, non_streaming=True)
    assert options["use_web"] is expected


def test_chat_ignores_stale_workspace(monkeypatch):
    resolve = MagicMock(return_value=("", "/missing"))
    monkeypatch.setattr(chat_routes, "_resolve_request_workspace", resolve)
    agent, fallback, _, _ = drive_chat_stream(
        monkeypatch, {"mode": "chat", "workspace": "/missing"},
    )
    resolve.assert_not_called()
    assert fallback and not agent


@pytest.mark.parametrize("options", [
    {"mode": "agent"},
    {"mode": "chat", "plan_mode": "true"},
    {"mode": "chat", "approved_plan": "Update README"},
])
def test_workspace_actions_reject_stale_folder(monkeypatch, options):
    monkeypatch.setattr(chat_routes, "_resolve_request_workspace", lambda *_: ("", "/missing"))
    with pytest.raises(chat_routes.HTTPException) as exc:
        drive_chat_stream(monkeypatch, {**options, "workspace": "/missing"})
    assert exc.value.status_code == 409


def test_agent_max_rounds_setting_is_forwarded(monkeypatch):
    """The Settings round cap must reach stream_agent_loop.

    The route used to pass max_rounds=0 (unlimited), so the exposed
    agent_max_rounds setting had no effect.
    """
    captured, _, _, _ = drive_chat_stream(
        monkeypatch, {}, global_disabled=[], session_id="sess-rounds",
    )
    assert captured["max_rounds"] == 30


def test_agent_max_rounds_zero_means_unlimited(monkeypatch):
    """0 is the documented "unlimited" value and must not be clamped to 1."""
    captured, _, _, _ = drive_chat_stream(
        monkeypatch, {}, global_disabled=[], session_id="sess-rounds-0", rounds=0,
    )
    assert captured["max_rounds"] == 0


# ── Bash toggle matrix (issue #3229 + privilege fallback) ────────────

def test_private_chat_stays_private_when_next_request_omits_flag(monkeypatch):
    session = _FakeSession()
    drive_chat_stream(monkeypatch, {"incognito": "true"}, session=session)
    assert session.incognito is True
    captured, _, _, _ = drive_chat_stream(monkeypatch, {}, session=session)
    assert session.incognito is True
    assert "manage_memory" in captured["disabled_tools"]


def test_bash_unset_defers_to_privilege_grant(monkeypatch):
    """allow_bash unset + can_use_bash=True → bash NOT disabled (PASSES)."""
    captured, _, _, _ = drive_chat_stream(
        monkeypatch, {}, privs={"can_use_bash": True}, session_id="sess-b1",
    )
    assert captured, "agent loop was not reached"
    assert "bash" not in captured["disabled_tools"]


def test_bash_explicit_true_enables_for_privileged_user(monkeypatch):
    """allow_bash=true + can_use_bash=True → bash enabled (PASSES)."""
    captured, _, _, _ = drive_chat_stream(
        monkeypatch, {"allow_bash": "true"},
        privs={"can_use_bash": True}, session_id="sess-b2",
    )
    assert "bash" not in captured["disabled_tools"]


def test_bash_explicit_false_disables_even_for_admin(monkeypatch):
    """allow_bash=false is a hard deny even with the privilege (PASSES)."""
    captured, _, _, _ = drive_chat_stream(
        monkeypatch, {"allow_bash": "false"},
        privs={"can_use_bash": True}, session_id="sess-b3",
    )
    assert {"bash", "python"} <= set(captured["disabled_tools"])


def test_bash_unset_privilege_deny_disables(monkeypatch):
    """allow_bash unset + can_use_bash=False → bash/python/file tools out (PASSES)."""
    captured, _, _, _ = drive_chat_stream(
        monkeypatch, {}, privs={"can_use_bash": False}, session_id="sess-b4",
    )
    for tool in ("bash", "python", "read_file", "write_file"):
        assert tool in captured["disabled_tools"]


def test_bash_explicit_true_overridden_by_privilege_deny(monkeypatch):
    """Privilege gate wins over allow_bash=true (PASSES)."""
    captured, _, _, _ = drive_chat_stream(
        monkeypatch, {"allow_bash": "true"},
        privs={"can_use_bash": False}, session_id="sess-b5",
    )
    assert "bash" in captured["disabled_tools"]


def test_json_body_allow_bash_true_enables_bash(monkeypatch):
    """JSON API caller {"allow_bash": true} with no form field → bash on (PASSES)."""
    captured, _, _, _ = drive_chat_stream(
        monkeypatch, {},
        json_body={"allow_bash": "true"},
        privs={"can_use_bash": True}, session_id="sess-b6",
    )
    assert "bash" not in captured["disabled_tools"]


def test_json_body_allow_bash_false_disables_bash(monkeypatch):
    """JSON API caller {"allow_bash": false} → bash off (PASSES)."""
    captured, _, _, _ = drive_chat_stream(
        monkeypatch, {},
        json_body={"allow_bash": "false"},
        privs={"can_use_bash": True}, session_id="sess-b7",
    )
    assert "bash" in captured["disabled_tools"]


# ── Web toggle matrix (explicit per-turn opt-in) ─────────────────────

def test_web_disabled_by_default_without_explicit_setting(monkeypatch):
    """No web flags → web_search/web_fetch disabled (PASSES)."""
    captured, _, _, _ = drive_chat_stream(monkeypatch, {}, session_id="sess-w1")
    assert "builtin_browser" in captured["disabled_tools"]
    assert "web_search" in captured["disabled_tools"]
    assert "web_fetch" in captured["disabled_tools"]
    assert captured["forced_tools"] is None


def test_web_agent_toggle_true_enables_and_forces(monkeypatch):
    """allow_web_search=true → web enabled AND forced visible (PASSES)."""
    captured, _, _, _ = drive_chat_stream(
        monkeypatch, {"allow_web_search": "true"}, session_id="sess-w2",
    )
    # NOTE: the route passes `disabled_tools=None` when the merged set is
    # empty (routes/chat_routes.py stream_agent_loop call site) — normalize.
    assert "web_search" not in (captured["disabled_tools"] or ())
    assert "web_fetch" not in (captured["disabled_tools"] or ())
    assert set(captured["forced_tools"]) == set(WEB_TOOL_NAMES)


def test_web_chat_presearch_use_web_true_enables(monkeypatch):
    """use_web=true (chat pre-search) is an explicit web setting (PASSES)."""
    captured, _, _, _ = drive_chat_stream(
        monkeypatch, {"use_web": "true"}, session_id="sess-w3",
    )
    assert "web_search" not in (captured["disabled_tools"] or ())
    assert set(captured["forced_tools"]) == set(WEB_TOOL_NAMES)


def test_web_explicit_false_wins_over_use_web_true(monkeypatch):
    """allow_web_search=false hard-denies even with use_web=true (PASSES)."""
    captured, _, _, _ = drive_chat_stream(
        monkeypatch, {"allow_web_search": "false", "use_web": "true"},
        session_id="sess-w4",
    )
    assert "builtin_browser" in captured["disabled_tools"]
    assert "web_search" in captured["disabled_tools"]
    assert "web_fetch" in captured["disabled_tools"]


@pytest.mark.parametrize("fields,global_disabled,expected", [
    ({"use_web": "false"}, [], False),
    ({"use_web": "true", "allow_web_search": "false"}, [], False),
    ({"use_web": "true", "allow_web_search": False}, [], False),
    ({"use_web": "true"}, ["web_search"], False),
    ({"use_web": "true", "message": "Search my notes for receipts"}, [], False),
    ({"use_web": "true", "message": "Search the repo for account ids"}, [], False),
    ({"use_web": "true", "message": "Find docs for React online"}, [], True),
    ({"use_web": "true", "message": "hello world"}, [], False),
])
def test_web_preprocessing_respects_policy(monkeypatch, fields, global_disabled, expected):
    options = {}
    drive_chat_stream(monkeypatch, {"message": "Weather in Mumbai", **fields},
                      global_disabled=global_disabled, context_options=options, real_intent=True)
    assert options["use_web"] is expected


@pytest.mark.parametrize("message", [
    "Don't browse. What is the latest release?",
    "Please answer without searching the web.",
    "No web search please.",
    "Do not use the internet for this.",
])
def test_textual_web_opt_out(monkeypatch, message):
    options = {}
    captured, *_ = drive_chat_stream(
        monkeypatch, {"message": message, "use_web": "true", "search_context": "prior lookup"},
        real_intent=True, context_options=options,
    )
    assert not options["use_web"]
    assert options["search_context"] is None
    assert captured["forced_tools"] is None
    assert WEB_TOOL_NAMES.union({"builtin_browser", "trigger_research"}) <= set(captured["disabled_tools"])


@pytest.mark.parametrize("message,extras,expected", [
    ("What is the latest Python version?", {}, 1),
    ("BTC price today?", {"use_web": "true"}, 1),
    ("Search the web for hummingbirds", {"mode": "chat"}, 1),
    ("Weather in Mumbai", {"mode": "chat", "use_web": "true"}, 1),
    ("Search the web for pandas docs", {}, 1),
    ("Weather in Mumbai", {"mode": "chat"}, 1),
    ("Weather in Mumbai", {"search_context": "already looked up"}, 0),
    ("Weather in Mumbai", {"allow_web_search": "false"}, 0),
    ("Weather in Mumbai", {"incognito": "true"}, 0),
    ("Weather in Mumbai", {"attachments": '["doc-1"]'}, 0),
    ("Don't search the web. BTC price today?", {}, 0),
    ("Search my notes for receipts", {}, 0),
    ("Search Wikipedia for cats", {}, 0),
    ("SEARCH ON WEB", {"mode": "chat"}, 0),
    ("Search on the web", {"mode": "chat"}, 0),
    ("Can you look it up?", {}, 0),
    ("Explain binary search", {}, 0),
    ("Write a poem about the weather", {"use_web": "true"}, 0),
    ("Search for my email alice@example.com", {"use_web": "true"}, 0),
    ("Search for my email alice@example.com", {}, 0),
])
def test_lookup_runs_before_passive_agent(monkeypatch, message, extras, expected):
    from src.chat_processor import ChatProcessor

    monkeypatch.setattr("src.llm_core.llm_call", MagicMock(return_value=""))
    search = MagicMock(return_value=("evidence", [{"url": "https://example.org"}]))
    monkeypatch.setattr("src.chat_processor.comprehensive_web_search", search)
    captured, _, chunks, _ = drive_chat_stream(
        monkeypatch, {"message": message, "allow_web_search": "true", **extras},
        real_intent=True, processor=ChatProcessor(memory_manager=None, personal_docs_manager=None),
    )
    assert search.call_count == expected
    if expected:
        search.assert_called_once_with(message, time_filter=None, return_sources=True)
        assert captured["initial_web_sources"] == [{"url": "https://example.org"}]
        assert any("web_sources" in line for line in chunks)


@pytest.mark.parametrize("extra", [
    {"incognito": True},
    {"attachments": ["doc-1"]},
])
def test_non_streaming_lookup_respects_private_context(monkeypatch, extra):
    options = {}
    drive_chat_stream(
        monkeypatch,
        {"message": "Who is Alan Turing?", "use_web": True, **extra},
        context_options=options,
        real_intent=True,
        non_streaming=True,
    )
    assert options["use_web"] is False


@pytest.mark.parametrize("flag", ["use_web", "allow_web_search"])
@pytest.mark.parametrize("message", ["hello", "thanks", "What is 2 + 2?", "Explain binary search",
                                     "Write a Python function to reverse a list"])
def test_web_permission_keeps_ordinary_chat_direct(monkeypatch, flag, message):
    options = {}
    agent, fallback, *_ = drive_chat_stream(
        monkeypatch, {"mode": "chat", flag: "true", "message": message},
        real_intent=True, context_options=options,
    )
    assert not options["use_web"]
    assert fallback and not agent


@pytest.mark.parametrize("flag", ["allow_web_search", "use_web"])
@pytest.mark.parametrize("message", [
    "tell me about open ai skydive",
    "Find me about open ai sky dive",
    "tell be about sky dive seach one web",
    "Can you tell me about open ai skydive?",
    "Who is Alan Turing?",
    "What is the capital of France?",
])
def test_chat_web_toggle_presearch_lookup_worthy(monkeypatch, flag, message):
    """Chat mode with the web toggle on auto-searches lookup-worthy messages."""
    from src.chat_processor import ChatProcessor

    monkeypatch.setattr("src.llm_core.llm_call", MagicMock(return_value=""))
    search = MagicMock(return_value=("evidence", [{"url": "https://example.org"}]))
    monkeypatch.setattr("src.chat_processor.comprehensive_web_search", search)
    options = {}
    captured, fallback, chunks, _ = drive_chat_stream(
        monkeypatch, {"mode": "chat", "message": message, flag: "true"},
        real_intent=True, context_options=options,
        processor=ChatProcessor(memory_manager=None, personal_docs_manager=None),
    )
    assert options["use_web"] is True
    assert search.call_count == 1
    assert not captured and fallback
    assert any("web_sources" in line for line in chunks)


def _session_with_prior_web_turn():
    from core.models import ChatMessage

    session = _FakeSession()
    session.history = [
        ChatMessage("user", "tell me about open ai skydive"),
        ChatMessage(
            "assistant",
            "Found it — let me get the details.",
            metadata={
                "web_sources": [
                    {"url": "https://openai.com/index/meet-skydive/", "title": "Meet Skydive"},
                ],
                "tool_events": [
                    {"round": 1, "tool": "web_search", "command": "{}", "output": "ok", "exit_code": 0},
                ],
            },
        ),
    ]
    return session


@pytest.mark.parametrize("message", ["what", "so tell me", "re search on web", "it available", "retry websearch"])
def test_contextual_web_followup_escalates_without_short_presearch(monkeypatch, message):
    options = {}
    captured, fallback, _, _ = drive_chat_stream(
        monkeypatch,
        {"mode": "chat", "message": message, "allow_web_search": "true"},
        session=_session_with_prior_web_turn(),
        real_intent=True,
        real_followup=True,
        context_options=options,
    )
    assert captured, "contextual web follow-up should reach the agent loop"
    assert set(captured["forced_tools"]) == set(WEB_TOOL_NAMES)
    assert "web_search" not in (captured["disabled_tools"] or ())
    # The short reply needs recent context; the agent resolves it with tools
    # instead of pre-searching the literal word "what".
    assert options["use_web"] is False


def test_global_disabled_web_wins_over_explicit_enable(monkeypatch):
    """Admin global disabled_tools still deny web; forced set documents the
    conflict (enforcement sees disabled). PASSES."""
    captured, _, _, _ = drive_chat_stream(
        monkeypatch, {"allow_web_search": "true"},
        global_disabled=["web_search", "web_fetch"], session_id="sess-w5",
    )
    assert "web_search" in captured["disabled_tools"]
    assert "web_fetch" in captured["disabled_tools"]
    # Forced-vs-disabled precedence: the explicit turn setting still forces
    # visibility, but the merged disabled set wins at enforcement time.
    assert set(captured["forced_tools"]) == set(WEB_TOOL_NAMES)


# ── Propagation: tool_policy / owner / identity ──────────────────────

def test_tool_policy_propagated_and_consistent(monkeypatch):
    """disabled_tools passed to the loop equals the policy's merged set, and
    the policy blocks what the set contains (PASSES)."""
    captured, _, _, _ = drive_chat_stream(
        monkeypatch, {"allow_bash": "false"}, session_id="sess-p1",
    )
    policy = captured["tool_policy"]
    assert set(captured["disabled_tools"]) == set(policy.all_disabled_names())
    assert policy.blocks("bash")
    assert not policy.blocks("manage_notes")
    assert captured["owner"] == "alice"


def test_incognito_strips_memory_history_skill_tools(monkeypatch):
    """Incognito denies identity-linked tools (PASSES)."""
    captured, _, _, _ = drive_chat_stream(
        monkeypatch, {"incognito": "true"}, session_id="sess-p2",
    )
    for tool in ("manage_memory", "search_chats", "manage_skills"):
        assert tool in captured["disabled_tools"]


def test_can_use_agent_false_downgrades_to_direct_chat(monkeypatch):
    """can_use_agent=False never reaches the agent loop; the direct-chat
    branch runs instead (PASSES)."""
    captured, fallback, _, _ = drive_chat_stream(
        monkeypatch, {}, privs={"can_use_agent": False}, session_id="sess-p4",
    )
    assert captured == {}
    assert fallback, "expected fallback to the direct stream_llm path"


def test_can_use_research_false_suppresses_research(monkeypatch):
    """use_research=true + can_use_research=False → start_research never
    called (PASSES)."""
    captured, _, _, research_handler = drive_chat_stream(
        monkeypatch, {"use_research": "true"},
        privs={"can_use_research": False}, session_id="sess-p5",
    )
    assert captured, "agent loop was not reached"
    research_handler.start_research.assert_not_called()


# ── Privilege gates on the stream endpoint (mirror of /api/chat) ─────

def test_stream_allowed_models_403(monkeypatch):
    """Session model outside the allowlist → 403 before any LLM work (PASSES)."""
    import fastapi

    with pytest.raises(fastapi.HTTPException) as exc:
        drive_chat_stream(
            monkeypatch, {},
            privs={"allowed_models": ["allowed-model"], "max_messages_per_day": 0},
            session_id="sess-g1",
        )
    assert exc.value.status_code == 403


def test_stream_daily_cap_429(monkeypatch):
    """User at/over max_messages_per_day → 429 (PASSES)."""
    import fastapi

    with pytest.raises(fastapi.HTTPException) as exc:
        drive_chat_stream(
            monkeypatch, {},
            privs={"allowed_models": [], "max_messages_per_day": 1},
            cap_count=5,
            session_id="sess-g2",
        )
    assert exc.value.status_code == 429


# ── Plan mode (real /plan toggle, not a client-only illusion) ────────

def test_plan_mode_form_enables_readonly_allowlist(monkeypatch):
    captured, _, _, _ = drive_chat_stream(
        monkeypatch, {"plan_mode": "true", "allow_bash": "true"},
        privs={"can_use_bash": True}, session_id="sess-plan1",
    )
    assert captured, "agent loop was not reached"
    assert captured["plan_mode"] is True
    assert "bash" in captured["disabled_tools"]
    assert captured["approved_plan"] is None


def test_plan_mode_json_body_is_parsed(monkeypatch):
    captured, _, _, _ = drive_chat_stream(
        monkeypatch, {},
        json_body={"plan_mode": True},
        session_id="sess-plan2",
    )
    assert captured, "agent loop was not reached"
    assert captured["plan_mode"] is True


def test_plan_mode_suppresses_research(monkeypatch):
    _, _, _, research_handler = drive_chat_stream(
        monkeypatch, {"plan_mode": "true", "use_research": "true"},
        privs={"can_use_research": True}, session_id="sess-plan3",
    )
    research_handler.start_research.assert_not_called()


def test_plan_proposal_blocks_inline_and_background_writes(monkeypatch):
    memory_command = AsyncMock()
    post_tasks = MagicMock()
    captured, _, _, _ = drive_chat_stream(
        monkeypatch, {"message": "remember: test", "plan_mode": "true"},
        agent_reply="- [ ] inspect", memory_command=memory_command, post_tasks=post_tasks,
    )
    assert captured["plan_mode"]
    memory_command.assert_not_awaited()
    post_tasks.assert_called_once()
    assert post_tasks.call_args.kwargs["allow_background_extraction"] is False


def test_explicit_agent_workflow_overrides_pending_research(monkeypatch):
    captured, _, _, research_handler = drive_chat_stream(
        monkeypatch, {"use_research": "false", "mode": "agent"}, prior_mode="research_pending",
    )
    assert captured
    research_handler.start_research.assert_not_called()


def test_approved_plan_is_forwarded_for_one_execution_turn(monkeypatch):
    captured, _, _, _ = drive_chat_stream(
        monkeypatch, {"approved_plan": "- [ ] add test\n- [ ] run it"},
        session_id="sess-plan4",
    )
    assert captured, "agent loop was not reached"
    assert captured["approved_plan"] == "- [ ] add test\n- [ ] run it"
    assert captured["plan_mode"] is False


def test_approved_plan_is_ignored_while_plan_mode_is_on(monkeypatch):
    captured, _, _, _ = drive_chat_stream(
        monkeypatch, {"plan_mode": "true", "approved_plan": "- [ ] should not run"},
        session_id="sess-plan5",
    )
    assert captured, "agent loop was not reached"
    assert captured["plan_mode"] is True
    assert captured["approved_plan"] is None

@pytest.mark.parametrize("fields, privileges, global_denials", [
    ({"incognito": "true"}, {}, []),
    ({}, {"can_manage_memory": False}, []),
    ({}, {}, ["manage_skills"]),
])
def test_plan_preserves_independent_reader_denials(monkeypatch, fields, privileges, global_denials):
    options = {}
    captured, *_ = drive_chat_stream(
        monkeypatch, {**fields, "plan_mode": "true"}, privs=privileges,
        global_disabled=global_denials, context_options=options,
    )
    assert "skill" in captured["disabled_tools"]
    assert options["allow_tool_preprocessing"]
    assert not options["allow_document_creation"]


@pytest.mark.parametrize("query,enabled,allowed,mode,blocked", [
    ("search about psycology on wikipedia", True, True, "agent", False),
    ("retry on wikipedia", True, True, "agent", False),
    ("retry on wikipedia", False, True, "agent", True),
    ("search about psychology", True, True, "agent", True),
    ("search wikipedia for psychology", False, True, "agent", True),
    ("search wikipedia for psychology", True, False, "agent", True),
    ("search wikipedia for psychology", True, True, "chat", True),
    ("GO TO WIKIPEDIA AND SEARCH ABOUT PSYCO PEOPLE", True, True, "chat", False),
    ("Go to Wikipedia and search for psychologists", False, True, "chat", True),
    ("Go to Wikipedia and search for psychologists", True, False, "chat", True),
    ("Could you please open Wikipedia?", True, True, "chat", False),
])
def test_site_search_browser_policy(monkeypatch, query, enabled, allowed, mode, blocked):
    captured, _, _, _ = drive_chat_stream(
        monkeypatch, {"message": query, "mode": mode, "allow_web_search": str(enabled).lower()},
        privs={"can_use_browser": allowed}, real_intent=True,
    )
    assert ("builtin_browser" in captured["disabled_tools"]) == blocked
    assert "bash" in captured["disabled_tools"]
