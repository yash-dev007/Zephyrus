from unittest.mock import MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes import mcp_routes
from src.mcp_manager import McpManager


def test_mcp_lists_runtime_builtins_even_without_saved_servers(monkeypatch):
    manager = McpManager()
    manager._connections = {
        "memory": {"name": "Built-in: Memory", "status": "connected", "tool_count": 1},
        "builtin_browser": {"name": "Built-in: Browser", "status": "connecting"},
        "rag": {"name": "Built-in: RAG", "status": "error", "error": "private details"},
    }
    db = MagicMock()
    db.query.return_value.all.return_value = []
    monkeypatch.setattr(mcp_routes, "SessionLocal", lambda: db)
    monkeypatch.setattr(mcp_routes, "require_admin", lambda request: None)
    app = FastAPI()
    app.include_router(mcp_routes.setup_mcp_routes(manager))
    with TestClient(app) as client:
        rows = client.get("/api/mcp/servers").json()
        assert len(rows) == 3
        assert all(row["is_builtin"] for row in rows)
        assert rows[0]["enabled_tool_count"] == 1
        assert rows[1]["status"] == "connecting"
        assert rows[2]["status"] == "error" and "error" not in rows[2]

        manager._connections["builtin_browser"].update(status="connected", tool_count=31)
        db.query.return_value.all.return_value = [
            MagicMock(id="custom", transport="stdio", command="node", args=None, env=None,
                      url=None, is_enabled=True, oauth_config=None, disabled_tools='["write"]')
        ]
        db.query.return_value.all.return_value[0].name = "Custom"
        manager._connections["custom"] = {"status": "connected", "tool_count": 2}
        rows = client.get("/api/mcp/servers").json()
        assert len(rows) == 4
        by_id = {row["id"]: row for row in rows}
        assert by_id["builtin_browser"]["tool_count"] == 31
        assert by_id["custom"]["enabled_tool_count"] == 1
