"""Batch snapshots taken before the first placement write, under study_transaction."""
from __future__ import annotations

import hashlib
import shutil
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


def _copy(source: Path, target: Path) -> None:
    # Never reuse the connection holding BEGIN IMMEDIATE: it cannot back up itself.
    with (
        closing(sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True)) as src,
        closing(sqlite3.connect(target)) as dest,
    ):
        src.backup(dest)
        if dest.execute('PRAGMA quick_check').fetchone() != ('ok',):
            raise ValueError('水平测试快照校验失败')


def snapshot(db, run_id: str) -> str:
    """Publish a complete pair or raise, so the caller rolls back the command."""
    root = db.user_db_path.parent.resolve() / 'backups'
    root.mkdir(exist_ok=True)
    if root.resolve() != root:
        raise ValueError('备份目录不能指向档案外的位置')
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    tag = hashlib.sha256(run_id.encode()).hexdigest()[:12]
    folder = root / f'before-placement-{stamp}-{tag}-{uuid.uuid4().hex[:12]}'
    partial = folder.with_suffix('.partial')
    partial.mkdir()
    try:
        _copy(db.user_db_path, partial / 'user.db')
        _copy(db.relations_db_path, partial / 'relations.db')
        partial.rename(folder)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    return str(folder)
