import asyncio
import importlib.util
from pathlib import Path
import subprocess
import sys
import types


ROOT = Path(__file__).resolve().parent.parent


def _load_builtin_mcp(monkeypatch):
    core = types.ModuleType("core")
    core.__path__ = []
    platform_compat = types.ModuleType("core.platform_compat")
    platform_compat.IS_WINDOWS = False
    platform_compat.which_tool = lambda name: None
    monkeypatch.setitem(sys.modules, "core", core)
    monkeypatch.setitem(sys.modules, "core.platform_compat", platform_compat)

    spec = importlib.util.spec_from_file_location(
        "builtin_mcp_under_test",
        ROOT / "src" / "builtin_mcp.py",
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_npx_package_from_args_prefers_package_after_y_flag(monkeypatch):
    builtin_mcp = _load_builtin_mcp(monkeypatch)

    assert builtin_mcp._npx_package_from_args(
        ["-y", "@playwright/mcp@latest", "--headless"]
    ) == "@playwright/mcp@latest"


def test_npx_cache_check_detects_scoped_package_in_npx_cache(monkeypatch, tmp_path):
    builtin_mcp = _load_builtin_mcp(monkeypatch)
    package_json = (
        tmp_path
        / ".npm"
        / "_npx"
        / "9833c18b2d85bc59"
        / "node_modules"
        / "@playwright"
        / "mcp"
        / "package.json"
    )
    package_json.parent.mkdir(parents=True)
    package_json.write_text('{"name":"@playwright/mcp","version":"0.0.76"}', encoding="utf-8")

    async def unexpected_exec(*args, **kwargs):
        raise AssertionError("cache hit should not shell out to npx")

    monkeypatch.setattr(builtin_mcp, "_npm_cache_roots", lambda: [tmp_path / ".npm"])
    monkeypatch.setattr(builtin_mcp.asyncio, "create_subprocess_exec", unexpected_exec)

    assert asyncio.run(
        builtin_mcp._is_npx_package_cached(
            "npx",
            "@playwright/mcp@latest",
            timeout_s=2,
        )
    ) is True


def test_npx_cache_check_falls_back_when_async_subprocess_is_unsupported(monkeypatch, tmp_path):
    builtin_mcp = _load_builtin_mcp(monkeypatch)

    async def unsupported_exec(*args, **kwargs):
        raise NotImplementedError("subprocess transport unavailable")

    captured = {}

    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(args, 0, stdout=b"1.2.3\n", stderr=b"")

    monkeypatch.setattr(builtin_mcp.asyncio, "create_subprocess_exec", unsupported_exec)
    monkeypatch.setattr(builtin_mcp.subprocess, "run", fake_run)
    monkeypatch.setattr(builtin_mcp, "_npm_cache_roots", lambda: [tmp_path / ".npm"])

    assert asyncio.run(
        builtin_mcp._is_npx_package_cached(
            "npx.cmd",
            "@playwright/mcp@latest",
            timeout_s=2,
        )
    ) is True
    assert captured["args"] == [
        "npx.cmd",
        "--no-install",
        "@playwright/mcp@latest",
        "--version",
    ]
    assert captured["kwargs"]["capture_output"] is True
    assert captured["kwargs"]["timeout"] == 2


def test_npx_cache_check_fallback_treats_timeout_as_cache_miss(monkeypatch, tmp_path):
    builtin_mcp = _load_builtin_mcp(monkeypatch)

    async def unsupported_exec(*args, **kwargs):
        raise NotImplementedError("subprocess transport unavailable")

    def fake_run(args, **kwargs):
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr(builtin_mcp.asyncio, "create_subprocess_exec", unsupported_exec)
    monkeypatch.setattr(builtin_mcp.subprocess, "run", fake_run)
    monkeypatch.setattr(builtin_mcp, "_npm_cache_roots", lambda: [tmp_path / ".npm"])

    assert asyncio.run(
        builtin_mcp._is_npx_package_cached(
            "npx.cmd",
            "@playwright/mcp@latest",
            timeout_s=2,
        )
    ) is False


def test_bundled_browser_uses_installed_chromium_without_npx(monkeypatch):
    from unittest.mock import AsyncMock

    builtin = _load_builtin_mcp(monkeypatch)
    monkeypatch.setenv("ZEPHYRUS_BROWSER_MCP_URL", "http://browser:8931/mcp")
    monkeypatch.setattr(builtin, "_BUILTIN_SERVERS", {})
    monkeypatch.setattr(builtin, "MCP_DISABLED", False)
    monkeypatch.setattr(builtin.asyncio, "sleep", AsyncMock())
    cached = AsyncMock(return_value=False)
    monkeypatch.setattr(builtin, "_is_npx_package_cached", cached)
    manager = types.SimpleNamespace(connect_server=AsyncMock(return_value=True))

    async def run():
        await builtin.register_builtin_servers(manager)
        await asyncio.gather(*builtin._BG_TASKS)

    asyncio.run(run())
    cached.assert_not_called()
    options = manager.connect_server.call_args.kwargs
    assert options["transport"] == "http"
    assert options["url"] == "http://browser:8931/mcp"
    assert options["server_id"] == "builtin_browser"


def test_browser_reconnect_does_not_repeat_a_click(monkeypatch):
    from unittest.mock import AsyncMock
    from src.mcp_manager import McpManager

    monkeypatch.setenv("ZEPHYRUS_BROWSER_MCP_URL", "http://browser:8931/mcp")
    manager = McpManager()
    manager._sessions["builtin_browser"] = object()
    manager._do_call = AsyncMock(side_effect=ConnectionError("closed"))
    manager.disconnect_server = AsyncMock()
    manager.connect_server = AsyncMock(return_value=True)
    result = asyncio.run(manager.call_tool("mcp__builtin_browser__browser_click", {"target": "e3"}))
    manager._do_call.assert_awaited_once()
    assert manager.connect_server.call_args.kwargs["transport"] == "http"
    assert result["exit_code"] == 1
    assert "may have completed" in result["error"]
