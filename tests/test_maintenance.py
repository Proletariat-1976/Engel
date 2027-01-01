"""Tests for storage inspection, safe backup pruning, and SQLite VACUUM."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.core.database import DatabaseManager
from app.core.maintenance import prune_backups, storage_status, vacuum_databases


def _make_db(folder: Path, *, user_name: str = "user_data.db") -> DatabaseManager:
    folder.mkdir(parents=True, exist_ok=True)
    db = DatabaseManager(
        seed_db_path=folder / "seed.db",
        user_db_path=folder / user_name,
        roots_db_path=folder / "roots.db",
    )
    db.init_all()
    return db


def _write_sized(path: Path, size: int, mtime: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    os.utime(path, (mtime, mtime))


OLD = 'user_data.v4-20261201T000000000000Z-aaaaaaaa.db'
NEW = 'user_data.v5-20261203T000000000000Z-aaaaaaaa.db'
FIRST = 'before-placement-20261202T000000000000Z-aaaaaaaaaaaa-bbbbbbbbbbbb'
LAST = 'before-placement-20261204T000000000000Z-aaaaaaaaaaaa-bbbbbbbbbbbb'


def test_storage_status_and_prune_groups_wal_files(tmp_path: Path) -> None:
    db = _make_db(tmp_path / "user")
    backups = db.user_db_path.parent / "backups"
    backups.mkdir()

    # Group 1 (oldest): single db with WAL/SHM/relations companions
    _write_sized(backups / OLD, 1000, 1000)
    _write_sized(backups / (OLD+'-wal'), 200, 1001)
    _write_sized(backups / (OLD+'-shm'), 100, 1002)
    _write_sized(backups / (OLD+'.relations.db'), 300, 1003)

    # Group 2: folder snapshot
    _write_sized(backups / FIRST / "user.db", 1500, 2000)
    _write_sized(backups / FIRST / "relations.db", 500, 2000)

    # Group 3: standalone db
    _write_sized(backups / NEW, 3000, 3000)

    # Group 4 (newest): folder snapshot
    _write_sized(backups / LAST / "user.db", 3500, 4000)
    _write_sized(backups / LAST / "relations.db", 500, 4000)
    protected = ['old.vprofile','manual/user.db','custom.db',FIRST.replace('20261202','20261101')+'/old.vprofile']
    for name in protected:
        _write_sized(backups / name, 100, 100)

    # In-progress partial directory must be ignored and untouched
    partial = backups / "before-placement-temp.partial"
    _write_sized(partial / "user.db", 500, 500)

    status = storage_status(db)
    assert status["shared_backups"] is None
    assert status["profile_backups"]["group_count"] == 4
    assert status["profile_backups"]["total_bytes"] == 1000 + 200 + 100 + 300 + 2000 + 3000 + 4000

    with pytest.raises(ValueError):
        prune_backups(db, scope="profile", keep_latest=0)
    with pytest.raises(ValueError):
        prune_backups(db, scope="shared", keep_latest=1)

    res = prune_backups(db, scope="profile", keep_latest=2)
    assert res["removed_groups"] == 2
    assert res["removed_items"] == 5  # 4 companion files + 1 folder
    assert res["kept_groups"] == 2
    assert res["freed_bytes"] == 3600

    assert not list(backups.glob(OLD+'*'))
    assert not (backups / FIRST).exists()
    assert (backups / NEW).is_file()
    assert (backups / LAST).is_dir()
    assert all((backups / name).read_bytes()==b'x'*100 for name in protected)
    assert partial.is_dir()


def test_shared_backups_from_subprofile(tmp_path: Path) -> None:
    root = tmp_path / "user"
    sub_dir = root / "profiles" / ("a" * 32)
    db = _make_db(sub_dir, user_name="user.db")

    profile_backups = sub_dir / "backups"
    _write_sized(profile_backups / OLD, 100, 1000)
    shared_backups = root / "backups"
    _write_sized(shared_backups / OLD, 1500, 1000)
    _write_sized(shared_backups / NEW, 2500, 2000)

    status = storage_status(db)
    assert status["profile_backups"]["group_count"] == 1
    assert status["shared_backups"] is not None
    assert status["shared_backups"]["group_count"] == 2

    res = prune_backups(db, scope="shared", keep_latest=1)
    assert res["removed_groups"] == 1
    assert res["freed_bytes"] == 1500
    assert not (shared_backups / OLD).exists()
    assert (shared_backups / NEW).is_file()
    assert (profile_backups / OLD).is_file()


def test_vacuum_reclaims_freed_space(tmp_path: Path) -> None:
    db = _make_db(tmp_path / "vac")
    with db._connect_user(write=True) as conn:
        conn.execute("CREATE TABLE bloat_tmp (id INTEGER PRIMARY KEY, payload TEXT)")
        conn.executemany(
            "INSERT INTO bloat_tmp (payload) VALUES (?)",
            [("A" * 2048,) for _ in range(400)],
        )
    with db._connect_user(write=True) as conn:
        conn.execute("DROP TABLE bloat_tmp")

    before = storage_status(db)
    assert before["reclaimable_bytes"] > 0

    res = vacuum_databases(db)
    assert res["after_bytes"] < res["before_bytes"]
    assert res["freed_bytes"] > 0
    assert res["status"]["reclaimable_bytes"] == 0

    # Verify DB remains healthy and readable after VACUUM
    with db._connect_user(write=False) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_maintenance_api_endpoints(tmp_path: Path) -> None:
    db = _make_db(tmp_path / "api")
    backups = db.user_db_path.parent / "backups"
    _write_sized(backups / OLD, 1024, 1000)
    _write_sized(backups / NEW, 2048, 2000)

    token = "test-maintenance-token"
    app = create_app(db=db, session_token=token)
    client = TestClient(app)
    headers = {"X-Engel-Token": token}

    assert client.get("/api/maintenance/storage").status_code == 403
    assert client.post("/api/maintenance/backups/prune", json={"scope": "profile", "keep_latest": 1}).status_code == 403
    assert client.post("/api/maintenance/vacuum").status_code == 403

    r_status = client.get("/api/maintenance/storage", headers=headers)
    assert r_status.status_code == 200
    body = r_status.json()
    assert body["profile_backups"]["group_count"] == 2
    assert any(d["key"] == "user" and d["exists"] for d in body["databases"])

    r_bad = client.post(
        "/api/maintenance/backups/prune",
        headers=headers,
        json={"scope": "profile", "keep_latest": 0},
    )
    assert r_bad.status_code == 422

    r_prune = client.post(
        "/api/maintenance/backups/prune",
        headers=headers,
        json={"scope": "profile", "keep_latest": 1},
    )
    assert r_prune.status_code == 200
    assert r_prune.json()["removed_groups"] == 1
    assert r_prune.json()["kept_groups"] == 1

    r_vac = client.post("/api/maintenance/vacuum", headers=headers)
    assert r_vac.status_code == 200
    assert "details" in r_vac.json()
    assert r_vac.json()["status"]["reclaimable_bytes"] == 0
