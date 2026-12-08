"""Static regressions for the 2026 harness slash-command surface.

The command registry lives in ``static/js/slashCommands.js``. These tests pin
the commands added for context/tool/health/repo workflows so a future edit
cannot silently drop one or re-hide ``/help``.
"""

from pathlib import Path


_REPO = Path(__file__).resolve().parent.parent
_SLASH = (_REPO / "static" / "js" / "slashCommands.js").read_text(encoding="utf-8")
_CHAT = (_REPO / "static" / "js" / "chat.js").read_text(encoding="utf-8")
_ROUTES = (_REPO / "routes" / "chat_routes.py").read_text(encoding="utf-8")


def _registry_block() -> str:
    start = _SLASH.index("const COMMANDS = {")
    end = _SLASH.index("\n// ── Legacy aliases", start)
    return _SLASH[start:end]


def _legacy_block() -> str:
    start = _SLASH.index("export const LEGACY_ALIASES = {")
    end = _SLASH.index("\n};", start)
    return _SLASH[start:end]


def test_harness_commands_are_registered():
    registry = _registry_block()
    expected = {
        "context": "_cmdContext",
        "tools": "_cmdTools",
        "doctor": "_cmdDoctor",
        "init": "_cmdInit",
        "review": "_cmdReview",
        "diff": "_cmdDiff",
        "plan": "_cmdPlan",
        "status": "_cmdStatus",
        "logout": "_cmdLogout",
        "exit": "_cmdExit",
    }
    for name, handler in expected.items():
        assert f"  {name}: {{" in registry, f"missing /{name} in COMMANDS"
        assert f"handler: {handler}" in registry, f"/{name} must use {handler}"


def test_help_is_discoverable_and_in_autocomplete():
    registry = _registry_block()
    help_block = registry[registry.index("  help: {"):registry.index("  note: {")]
    assert "hidden: true" not in help_block
    assert "handler: _cmdHelp" in help_block


def test_status_is_no_longer_a_toggle_alias():
    # /status used to silently redirect to /toggle's internal _show sub. It is
    # now a real status command; keep the legacy alias from coming back.
    assert "'status':" not in _legacy_block()
    assert "  status: {" in _registry_block()


def test_bang_shell_shorthand_is_dispatched():
    assert "input.startsWith('!')" in _SLASH
    assert "return await _cmdShell([shellCmd], ctx);" in _SLASH


def test_new_handlers_use_real_backend_contracts():
    # /context must read the real context-length endpoint.
    assert "/context_info" in _SLASH
    # /tools must use the existing tool registry, not a fake local list.
    assert "/api/tools" in _SLASH
    # /doctor must aggregate the real diagnostics + harness endpoints.
    assert "/api/diagnostics/services" in _SLASH
    assert "/api/harness/runtime" in _SLASH
    # /diff must run in the active workspace.
    assert "cwd: ws" in _SLASH
    # /logout must call the real auth route.
    assert "/api/auth/logout" in _SLASH


def test_clear_distinguishes_transcript_from_context():
    assert "Transcript cleared. The conversation context is unchanged" in _SLASH
    assert "Clear visible transcript (context kept)" in _SLASH


def test_help_categories_cover_the_new_groups():
    assert "'Agent'" in _SLASH
    assert "'Account'" in _SLASH


def test_plan_mode_is_wired_end_to_end():
    # /plan must be a real command with the documented subcommands.
    assert "async function _cmdPlan(" in _SLASH
    assert "/plan approve" in _SLASH
    assert "/plan status" in _SLASH
    # The client sends the actual backend fields; it must not fake a plan.
    assert "preparePlanRequest(fd, planning, approval)" in _CHAT
    # The route must parse plan_mode instead of hardcoding it off.
    assert "plan_mode = False" not in _ROUTES
    assert 'form_data.get("plan_mode"' in _ROUTES
    # Plan mode is a modifier on agent mode.
    assert 'if plan_mode:' in _ROUTES
    assert 'chat_mode = "agent"' in _ROUTES


def test_completed_stream_drives_plan_capture():
    assert "captureProposal?.(json)" in _CHAT
    assert "captureProposal?.('[DONE]')" in _CHAT
