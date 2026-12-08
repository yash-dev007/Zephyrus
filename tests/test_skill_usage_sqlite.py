"""Independent release: durable, atomic skill usage accounting.

Counters move to SQLite. The legacy ``_usage.json`` sidecar is imported once in
one transaction and then kept as a best-effort compatibility mirror so existing
routes/tests that read it keep working.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

import pytest

from services.memory.skill_usage import (
    SkillUsageMigrationError,
    SkillUsageStore,
    get_usage_store,
    reset_usage_stores,
)


@pytest.fixture(autouse=True)
def _clean_stores():
    reset_usage_stores()
    yield
    reset_usage_stores()


def _store(tmp_path: Path) -> SkillUsageStore:
    return SkillUsageStore(str(tmp_path / "app.db"))


def test_atomic_increments_under_concurrency(tmp_path):
    store = _store(tmp_path)
    store.record_use("alpha", owner="alice")  # create the row first
    errors = []

    def worker():
        try:
            for _ in range(20):
                store.record_use("alpha", owner="alice")
        except Exception as exc:  # pragma: no cover - surfaced via assert
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert store.get("alpha", owner="alice")["uses"] == 201


def test_match_and_use_are_separate_counters(tmp_path):
    store = _store(tmp_path)
    store.record_match("alpha", owner="alice")
    store.record_match("alpha", owner="alice")
    store.record_use("alpha", owner="alice")

    row = store.get("alpha", owner="alice")
    assert row["matched"] == 2
    assert row["uses"] == 1
    assert row["last_matched"] is not None
    assert row["last_used"] is not None


def test_batch_match_counts_each_name_once_per_call(tmp_path):
    store = _store(tmp_path)
    store.record_matches(["alpha", "beta", "alpha"], owner="alice")
    store.record_matches(["alpha"], owner="alice")

    assert store.get("alpha", owner="alice")["matched"] == 2
    assert store.get("beta", owner="alice")["matched"] == 1


def test_migration_preserves_historical_fields_and_backs_up(tmp_path):
    sidecar = tmp_path / "skills" / "_usage.json"
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text(
        json.dumps({
            "bare-skill": {"uses": 7, "last_used": 100, "matched": 2,
                            "last_matched": 90, "audit_verdict": "pass"},
            "alice::owned": {
                "uses": 3,
                "last_used": 200,
                "audit_verdict": "pass",
                "audit_by_teacher": True,
                "audit_worker_model": "worker-1",
                "audit_teacher_model": "teacher-1",
                "audited_at": 123.5,
                "necessity": {"necessary": True, "redundant_with": [], "reason": "unique"},
            },
        }),
        encoding="utf-8",
    )

    store = _store(tmp_path)
    imported = store.migrate_from_json(str(sidecar))
    assert imported == 2

    assert store.get("bare-skill")["uses"] == 7
    alice = store.get("owned", owner="alice")
    assert alice["uses"] == 3
    assert alice["audit_by_teacher"] is True
    assert alice["audit_worker_model"] == "worker-1"
    assert alice["audit_teacher_model"] == "teacher-1"
    assert alice["audited_at"] == 123.5
    assert alice["necessity"]["reason"] == "unique"

    assert (tmp_path / "skills" / "_usage.json.bak").is_file()
    # Second run is a no-op thanks to the marker.
    assert store.migrate_from_json(str(sidecar)) == 0


def test_malformed_entry_stops_migration_before_switching(tmp_path):
    sidecar = tmp_path / "skills" / "_usage.json"
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text(
        json.dumps({
            "good": {"uses": 1},
            "alice::too::many": {"uses": 2},
            "bad": "not a dict",
        }),
        encoding="utf-8",
    )

    store = _store(tmp_path)
    with pytest.raises(SkillUsageMigrationError) as exc:
        store.migrate_from_json(str(sidecar))

    message = str(exc.value)
    assert "too::many" in message
    assert "bad" in message
    assert store.all_entries() == {}
    with sqlite3.connect(str(tmp_path / "app.db")) as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM skill_usage_migrations"
        ).fetchone()
    assert row[0] == 0


def test_rename_owner_moves_rows(tmp_path):
    store = _store(tmp_path)
    store.record_use("alpha", owner="alice")
    store.record_match("alpha", owner="alice")
    store.record_use("beta", owner="carol")

    store.rename_owner("Alice", "alice2")

    assert store.get("alpha", owner="alice2")["uses"] == 1
    assert store.get("alpha", owner="alice2")["matched"] == 1
    assert store.get("alpha", owner="alice")["uses"] == 0
    assert store.get("beta", owner="carol")["uses"] == 1


def test_skills_manager_writes_sqlite_and_mirrors_sidecar(tmp_path):
    from services.memory.skills import SkillsManager

    skill_dir = tmp_path / "skills" / "general" / "alpha"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: alpha\ndescription: alpha\nowner: alice\n"
        "status: published\n---\n\n## Procedure\n1. step\n",
        encoding="utf-8",
    )

    sm = SkillsManager(str(tmp_path))
    sm.record_match("alpha", owner="alice")
    sm.record_use("alpha", owner="alice")

    with sqlite3.connect(str(tmp_path / "app.db")) as conn:
        row = conn.execute(
            "SELECT uses, matched FROM skill_usage WHERE owner='alice' AND name='alpha'"
        ).fetchone()
    assert row == (1, 1)

    mirror = json.loads((tmp_path / "skills" / "_usage.json").read_text(encoding="utf-8"))
    assert mirror["alice::alpha"]["uses"] == 1
    assert mirror["alice::alpha"]["matched"] == 1


def test_existing_sidecar_is_imported_on_first_manager_use(tmp_path):
    from services.memory.skills import SkillsManager

    skill_dir = tmp_path / "skills" / "general" / "alpha"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: alpha\ndescription: alpha\nowner: alice\n"
        "status: published\n---\n\n## Procedure\n1. step\n",
        encoding="utf-8",
    )
    (tmp_path / "skills" / "_usage.json").write_text(
        json.dumps({"alice::alpha": {"uses": 5, "last_used": 42}}),
        encoding="utf-8",
    )

    sm = SkillsManager(str(tmp_path))
    row = sm.load(owner="alice")[0]
    assert row["uses"] == 5
    assert row["last_used"] == 42


def test_get_usage_store_is_shared_per_data_root(tmp_path):
    a = get_usage_store(str(tmp_path))
    b = get_usage_store(str(tmp_path))
    assert a is b


def test_failed_migration_can_retry_after_interruption(tmp_path):
    sidecar = tmp_path / "skills" / "_usage.json"
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text(json.dumps({"bad": "not a dict"}), encoding="utf-8")

    store = _store(tmp_path)
    with pytest.raises(SkillUsageMigrationError):
        store.migrate_from_json(str(sidecar))
    assert store.all_entries() == {}

    # Simulate the operator fixing the sidecar and restarting the process.
    sidecar.write_text(
        json.dumps({"alice::alpha": {"uses": 4, "last_used": 99}}),
        encoding="utf-8",
    )
    assert store.migrate_from_json(str(sidecar)) == 1
    assert store.get("alpha", owner="alice")["uses"] == 4


def test_lazy_migration_failure_preserves_original_and_retries(tmp_path):
    path = tmp_path / "_usage.json"
    raw = '{"keep":{"uses":5},"invalid":false}'
    path.write_text(raw)
    store = SkillUsageStore(str(tmp_path / "app.db"), sidecar_path=str(path))
    for operation in (store.all_entries, lambda: store.record_use("keep"), store.mirror_to_json):
        with pytest.raises(SkillUsageMigrationError):
            operation()
        assert path.read_text() == raw
    path.write_text('{"keep":{"uses":5}}')
    store.record_use("keep")
    assert store.get("keep")["uses"] == 6


def test_new_worker_never_imports_compatibility_mirror(tmp_path):
    path = tmp_path / "_usage.json"
    db = str(tmp_path / "app.db")
    first = SkillUsageStore(db, sidecar_path=str(path))
    first.record_use("keep")
    first.mirror_to_json()
    first.record_use("keep")
    worker = SkillUsageStore(db, sidecar_path=str(path))
    assert worker.get("keep")["uses"] == 2
    assert not path.with_suffix(".json.bak").exists()


def test_concurrent_initialization_preserves_every_increment(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    path = tmp_path / "_usage.json"
    path.write_text('{"keep":{"uses":8}}')
    workers = [SkillUsageStore(str(tmp_path / "app.db"), sidecar_path=str(path)) for _ in range(3)]
    barrier = threading.Barrier(6)

    def update(i):
        barrier.wait()
        workers[i % len(workers)].record_use("keep")

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(update, range(6)))
    assert workers[0].get("keep")["uses"] == 14
