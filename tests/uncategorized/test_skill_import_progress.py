import json
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes import skills_routes
from services.memory import skill_importer


@pytest.mark.parametrize("fail", [False, True])
def test_import_progress(monkeypatch, fail):
    manager = Mock()
    manager.import_bundle_from_files.return_value = {"name": "notes"}
    monkeypatch.setattr(skills_routes, "require_admin", lambda request: None)
    monkeypatch.setattr(skills_routes, "require_user", lambda request: "owner")
    monkeypatch.setattr("src.event_bus.fire_event", Mock())

    def fetch(url, *, progress=None):
        if progress:
            for fraction in (0, 0.5, 0.5, 0.25):
                progress(fraction)
        if fail:
            raise skill_importer.SkillImportError("Download failed")
        return {"SKILL.md": "notes"}, None

    monkeypatch.setattr(skill_importer, "fetch_skill_bundle", fetch)
    app = FastAPI()
    app.include_router(skills_routes.setup_skills_routes(manager))
    path = "/api/skills/import-from-url"
    payload = {"url": "https://github.com/example/notes"}
    with TestClient(app) as client:
        response = client.post(path, json=payload, headers={"Accept": "text/event-stream"})
        assert response.headers["content-type"].startswith("text/event-stream")
        events = [json.loads(line[5:]) for line in response.iter_lines() if line]
        percents = [event["percent"] for event in events if "percent" in event]
        if fail:
            assert percents == [10, 50]
            assert events[-1] == {"error": "Download failed"}
            manager.import_bundle_from_files.assert_not_called()
        else:
            assert percents == [10, 50, 95, 100]
            assert events[-1]["skill"]["name"] == "notes"
            manager.import_bundle_from_files.assert_called_once_with(
                {"SKILL.md": "notes"}, owner="owner", source_url=payload["url"]
            )
        plain = client.post(path, json=payload)
        assert plain.status_code == (400 if fail else 200)
        assert "percent" not in plain.json()
