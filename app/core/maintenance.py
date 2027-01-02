"""Read-only storage inspection, old-snapshot pruning, and SQLite VACUUM helpers."""

from __future__ import annotations

import os
import re
import sqlite3
import stat
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.core.database import DatabaseManager

_COMPANION_SUFFIXES = (
    ".db.relations.db-wal",
    ".db.relations.db-shm",
    ".db.relations.db-journal",
    ".db.relations.db",
    ".db-wal",
    ".db-shm",
    ".db-journal",
)


def _profile_backups_dir(db: DatabaseManager) -> Path:
    return db.user_db_path.parent / "backups"


def _shared_backups_dir(db: DatabaseManager) -> Path | None:
    # Sub-profiles live under <root>/profiles/<id>/user.db; the legacy root
    # backups directory sits at <root>/backups/.
    if db.user_db_path.parent.parent.name == "profiles":
        return db.user_db_path.parent.parent.parent / "backups"
    return None


def _is_reparse_point(info: os.stat_result) -> bool:
    if stat.S_ISLNK(info.st_mode):
        return True
    attrs = getattr(info, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    return bool(attrs & reparse_flag)


def _is_safe_child(parent: Path, child: Path) -> bool:
    try:
        parent_resolved = parent.resolve()
        info = child.lstat()
        if _is_reparse_point(info):
            return False
        child_resolved = child.resolve()
        if child_resolved == parent_resolved:
            return False
        return child_resolved.is_relative_to(parent_resolved)
    except OSError:
        return False


def _snapshot_group_key(name: str) -> str:
    lower = name.lower()
    for suffix in _COMPANION_SUFFIXES:
        if lower.endswith(suffix):
            return name[: -len(suffix)] + ".db"
    return name


def _entry_stats(path: Path) -> tuple[int, float]:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        return int(info.st_size), float(info.st_mtime)
    total = 0
    latest: float | None = None
    for root, _dirs, files in os.walk(path, followlinks=False):
        root_path = Path(root)
        for fname in files:
            fp = root_path / fname
            try:
                fst = fp.lstat()
                if _is_reparse_point(fst):
                    continue
                total += int(fst.st_size)
                if latest is None or fst.st_mtime > latest:
                    latest = float(fst.st_mtime)
            except OSError:
                continue
    return total, (latest if latest is not None else float(info.st_mtime))


def _automatic_snapshot(folder: Path, child: Path) -> bool:
    """Accept only the layouts created by migrations and placement_backup."""
    if not _is_safe_child(folder, child):
        return False
    stamp = r'\d{8}T\d{12}Z'
    if child.is_file():
        key = _snapshot_group_key(child.name)
        return bool(re.fullmatch(r'user(?:_data)?\.v\d+-' + stamp + r'-[a-f0-9]{8}\.db', key)
                    and (folder / key).is_file() and _is_safe_child(folder, folder / key))
    if not re.fullmatch('before-placement-' + stamp + r'-[a-f0-9]{12}-[a-f0-9]{12}', child.name):
        return False
    items = list(child.iterdir())
    return ({item.name for item in items} == {'user.db', 'relations.db'}
            and all(_is_safe_child(child, item) and item.is_file() for item in items))


def _scan_backups(folder: Path | None) -> dict[str, Any]:
    if folder is None or not folder.is_dir() or _is_reparse_point(folder.lstat()):
        return {
            "exists": False,
            "group_count": 0,
            "total_bytes": 0,
            "total_mb": 0.0,
            "groups": [],
        }

    grouped: dict[str, dict[str, Any]] = {}
    for child in folder.iterdir():
        try:
            if not _automatic_snapshot(folder, child):
                continue
            size_bytes, mtime = _entry_stats(child)
        except OSError:
            continue
        key = _snapshot_group_key(child.name)
        bucket = grouped.get(key)
        if bucket is None:
            grouped[key] = {
                "key": key,
                "items": [child.name],
                "bytes": size_bytes,
                "mtime": mtime,
            }
        else:
            bucket["items"].append(child.name)
            bucket["bytes"] += size_bytes
            if mtime > bucket["mtime"]:
                bucket["mtime"] = mtime

    groups = sorted(grouped.values(), key=lambda g: (g["mtime"], g["key"]), reverse=True)
    total_bytes = 0
    for g in groups:
        g["items"].sort()
        g["mb"] = round(g["bytes"] / (1024 * 1024), 2)
        g["mtime_iso"] = datetime.fromtimestamp(g["mtime"], tz=timezone.utc).isoformat()
        total_bytes += g["bytes"]

    return {
        "exists": True,
        "group_count": len(groups),
        "total_bytes": total_bytes,
        "total_mb": round(total_bytes / (1024 * 1024), 2),
        "groups": groups,
    }


def _db_file_family_bytes(path: Path) -> int:
    total = 0
    for suffix in ("", "-wal", "-shm"):
        candidate = path.with_name(path.name + suffix)
        try:
            if candidate.is_file():
                total += int(candidate.stat().st_size)
        except OSError:
            continue
    return total


def _db_freelist_bytes(path: Path) -> int:
    if not path.is_file():
        return 0
    try:
        uri = path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=5.0)) as conn:
            conn.execute("PRAGMA busy_timeout = 5000;")
            page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
            freelist = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
            return max(0, page_size * freelist)
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return 0


def storage_status(db: DatabaseManager) -> dict[str, Any]:
    """Return read-only storage usage for the active profile's databases and backups."""
    targets = (
        ("user", db.user_db_path),
        ("relations", db.relations_db_path),
        ("roots", db.roots_db_path),
        ("seed", db.seed_db_path),
    )
    databases: list[dict[str, Any]] = []
    db_total_bytes = 0
    reclaimable_bytes = 0
    for key, path in targets:
        exists = path.is_file()
        size_bytes = _db_file_family_bytes(path) if exists else 0
        free_bytes = _db_freelist_bytes(path) if exists and key != "seed" else 0
        db_total_bytes += size_bytes
        reclaimable_bytes += free_bytes
        databases.append(
            {
                "key": key,
                "name": path.name,
                "exists": exists,
                "bytes": size_bytes,
                "mb": round(size_bytes / (1024 * 1024), 2),
                "reclaimable_bytes": free_bytes,
                "reclaimable_mb": round(free_bytes / (1024 * 1024), 2),
            }
        )

    shared_dir = _shared_backups_dir(db)
    return {
        "data_dir": str(db.user_db_path.parent),
        "databases": databases,
        "db_total_bytes": db_total_bytes,
        "db_total_mb": round(db_total_bytes / (1024 * 1024), 2),
        "reclaimable_bytes": reclaimable_bytes,
        "reclaimable_mb": round(reclaimable_bytes / (1024 * 1024), 2),
        "profile_backups": _scan_backups(_profile_backups_dir(db)),
        "shared_backups": _scan_backups(shared_dir) if shared_dir is not None else None,
    }


def _remove_backup_item(folder: Path, name: str) -> None:
    target = folder / name
    if _is_reparse_point(folder.lstat()) or not _automatic_snapshot(folder, target):
        raise ValueError(f"备份路径异常，已跳过：{name}")
    info = target.lstat()
    if stat.S_ISDIR(info.st_mode):
        (target / 'relations.db').unlink()
        (target / 'user.db').unlink()
        target.rmdir()
    else:
        target.unlink()


def prune_backups(db: DatabaseManager, *, scope: str = "profile", keep_latest: int = 2) -> dict[str, Any]:
    """Keep the newest logical snapshot groups and remove older ones safely."""
    if scope not in ("profile", "shared"):
        raise ValueError("无效的备份范围")
    if isinstance(keep_latest, bool) or not isinstance(keep_latest, int) or not 1 <= keep_latest <= 50:
        raise ValueError("保留数量必须为 1–50 的整数")

    if scope == "profile":
        folder: Path | None = _profile_backups_dir(db)
    else:
        folder = _shared_backups_dir(db)
        if folder is None:
            raise ValueError("当前档案无独立的历史备份目录")

    scan = _scan_backups(folder)
    groups = scan["groups"]
    to_remove = groups[keep_latest:]
    removed_groups = 0
    removed_items = 0
    freed_bytes = 0

    for group in to_remove:
        # Companions are recognized only while the main snapshot exists.
        for item_name in sorted(group["items"], key=len, reverse=True):
            _remove_backup_item(folder, item_name)
            removed_items += 1
        freed_bytes += int(group["bytes"])
        removed_groups += 1

    return {
        "scope": scope,
        "keep_latest": keep_latest,
        "removed_groups": removed_groups,
        "removed_items": removed_items,
        "kept_groups": min(len(groups), keep_latest),
        "freed_bytes": freed_bytes,
        "freed_mb": round(freed_bytes / (1024 * 1024), 2),
        "status": storage_status(db),
    }


def vacuum_databases(db: DatabaseManager) -> dict[str, Any]:
    """Checkpoint WAL and VACUUM mutable SQLite stores outside any active transaction."""
    if getattr(db._transaction, "conn", None) is not None:
        raise RuntimeError("当前有进行中的学习事务，请稍后再整理数据库")

    targets = (
        ("user", db.user_db_path),
        ("relations", db.relations_db_path),
        ("roots", db.roots_db_path),
    )
    details: list[dict[str, Any]] = []
    total_before = 0
    total_after = 0

    with db._write_lock:
        for key, path in targets:
            if not path.is_file():
                continue
            before = _db_file_family_bytes(path)
            with closing(sqlite3.connect(str(path), timeout=10.0, isolation_level=None)) as conn:
                conn.execute("PRAGMA busy_timeout = 10000;")
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                conn.execute("VACUUM;")
            after = _db_file_family_bytes(path)
            freed = max(0, before - after)
            total_before += before
            total_after += after
            details.append(
                {
                    "key": key,
                    "name": path.name,
                    "before_bytes": before,
                    "after_bytes": after,
                    "freed_bytes": freed,
                    "freed_mb": round(freed / (1024 * 1024), 2),
                }
            )

    total_freed = max(0, total_before - total_after)
    return {
        "before_bytes": total_before,
        "after_bytes": total_after,
        "freed_bytes": total_freed,
        "freed_mb": round(total_freed / (1024 * 1024), 2),
        "details": details,
        "status": storage_status(db),
    }
