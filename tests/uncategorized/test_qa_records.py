"""Regression cases from the local QA upload, scheduler and record workflows."""

import asyncio
from io import BytesIO
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from PIL import Image

from tests.routes.test_gallery_null_user_routes import _client_with_gallery, gallery_routes
from tests.security.test_memory_owner_isolation import MemoryManager, memory_routes
from tests.security.test_notes_fail_closed_auth import Note, _client, env
from tests.uncategorized.test_personal_docs_exclusions import _make_manager
from tests.services.test_task_cookbook_admin_gate import (
    ScheduledTask, TaskRun, TaskScheduler, _seed_action_task, task_db,
)


def test_blank_memory_edit_preserves_text(monkeypatch, tmp_path):
    manager = MemoryManager(str(tmp_path))
    entry = manager.add_entry("Keep this", owner="alice")
    manager.save([entry])
    monkeypatch.setattr(memory_routes, "get_current_user", lambda request: "alice")
    router = memory_routes.setup_memory_routes(manager, MagicMock())
    update = next(r.endpoint for r in router.routes if r.name == "update_memory")
    with pytest.raises(HTTPException) as exc:
        update(None, entry["id"], " \t ", None)
    assert exc.value.status_code == 400
    assert manager.load_all()[0]["text"] == "Keep this"


async def test_invalid_checklist_preserves_items(env):
    app, _ = env
    async with _client(app) as c:
        c.headers["x-test-user"] = "alice"
        path = "/api/notes/note-alice"
        bad = {"items": ["string"]}
        assert (await c.put(path, json=bad)).status_code in (400, 422)
        assert (await c.get(path)).json()["items"] == [{"text": "t", "done": False}]
        assert (await c.post("/api/notes", json=bad)).status_code in (400, 422)


async def test_malformed_saved_checklist_rejects_toggle(env):
    app, factory = env
    with factory() as db:
        db.get(Note, "note-alice").items = '["string"]'
        db.commit()
    async with _client(app) as c:
        response = await c.post("/api/notes/note-alice/items/0/toggle", headers={"x-test-user": "alice"})
        assert response.status_code == 400


def test_gallery_rejects_corrupt_images_before_writing(monkeypatch, tmp_path):
    images = tmp_path / "images"
    monkeypatch.setattr(gallery_routes, "GENERATED_IMAGES_DIR", images)
    client = _client_with_gallery(monkeypatch, tmp_path)
    png = BytesIO()
    Image.new("RGB", (8, 8)).save(png, "PNG")
    data = png.getvalue()
    for payload in (b"invalid", data[:12], data[:45]):
        response = client.post("/api/gallery/upload", files={"file": ("photo.png", payload)})
        assert response.status_code == 400
    assert not list(images.glob("*"))
    files = {"file": ("photo.png", data)}
    assert client.post("/api/gallery/upload", files=files).json()["ok"]
    assert client.post("/api/gallery/upload", files=files).json()["duplicate"]
    assert len(list(images.glob("*"))) == 1


def test_gallery_video_bypasses_image_decoder(monkeypatch, tmp_path):
    monkeypatch.setattr(gallery_routes, "GENERATED_IMAGES_DIR", tmp_path / "images")
    client = _client_with_gallery(monkeypatch, tmp_path)
    video = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
    response = client.post("/api/gallery/upload", files={"file": ("clip.mp4", video, "video/mp4")})
    assert response.json()["ok"]


def test_repeat_personal_upload_refreshes_listing(tmp_path):
    manager = _make_manager(tmp_path)
    folder = tmp_path / "uploads"
    folder.mkdir()
    for name in ("first.txt", "second.txt"):
        (folder / name).write_text(name)
        manager.add_directory(str(folder), index=False)
        assert any(item["name"] == f"uploads/{name}" for item in manager.index)


@pytest.mark.parametrize("enabled", [True, False])
async def test_action_notification_preference(task_db, enabled):
    _seed_action_task(task_db, "action", "alice")
    with task_db() as db:
        db.get(ScheduledTask, "action").notifications_enabled = enabled
        db.add(TaskRun(id="run", task_id="action", status="queued"))
        db.commit()
    scheduler = TaskScheduler(MagicMock())
    scheduler._execute_action = AsyncMock(return_value=("Done", True))
    scheduler.add_notification = MagicMock()
    await scheduler._execute_task_locked("action", "run", gate_foreground=False, release_executing=False)
    with task_db() as db:
        assert db.get(TaskRun, "run").status == "success"
    if enabled:
        scheduler.add_notification.assert_called_once_with("action", "success", "action", owner="alice", body=None)
    else:
        scheduler.add_notification.assert_not_called()


@pytest.mark.parametrize("foreground", [True, False])
async def test_action_interruption_reason(task_db, foreground):
    _seed_action_task(task_db, "action", "alice")
    with task_db() as db:
        db.add(TaskRun(id="run", task_id="action", status="queued"))
        db.commit()
    started = asyncio.Event()

    async def wait_for_cancel(*args, **kwargs):
        started.set()
        await asyncio.Future()

    scheduler = TaskScheduler(MagicMock())
    scheduler._execute_action = wait_for_cancel
    scheduler._executing.add("action")
    handle = asyncio.create_task(scheduler._execute_task_locked(
        "action", "run", gate_foreground=False, release_executing=False,
    ))
    scheduler._task_handles["action"] = handle
    await asyncio.wait_for(started.wait(), timeout=5)
    if foreground:
        await scheduler.stop_background_tasks_for_foreground()
    else:
        await scheduler.stop_task("action")
    await handle
    with task_db() as db:
        run = db.get(TaskRun, "run")
        assert run.status == "aborted"
        assert run.error == ("Paused because Zephyrus became active" if foreground else "Stopped by user")
