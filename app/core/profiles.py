"""Local learning profiles. The original files remain the experiment profile in place."""
from __future__ import annotations

import re
import shutil
import sqlite3
import stat
import threading
import uuid
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from app import paths
from app.core.database import DatabaseManager


class ProfileCorruptionError(ValueError):
    """Raised when a profile index or database file fails integrity checks."""


def _is_reparse_point(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    reparse_flag = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x0400)
    return bool(getattr(info, 'st_file_attributes', 0) & reparse_flag)


def check_sqlite_health(path: Path, *, require_non_empty: bool = False) -> str | None:
    """Read-only SQLite integrity check. Returns None when healthy or absent."""
    if not path.exists():
        return None
    if _is_reparse_point(path):
        return f'数据库路径包含符号链接或重解析点：{path.name}'
    try:
        size = path.stat().st_size
    except OSError as exc:
        return f'无法读取数据库文件 {path.name}：{exc}'
    if size == 0:
        return '数据库文件为空或已截断' if require_non_empty else None
    try:
        uri = path.resolve().as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True, timeout=5.0)) as conn:
            conn.execute('PRAGMA busy_timeout = 5000;')
            row = conn.execute('PRAGMA quick_check(1)').fetchone()
            if not row or str(row[0]).lower() != 'ok':
                return f'数据库完整性检查失败（{path.name}）：{row[0] if row else "无结果"}'
    except (sqlite3.DatabaseError, OSError) as exc:
        return f'数据库文件已损坏或无法读取（{path.name}）：{exc}'
    return None


class Profiles:
    def __init__(self, original: DatabaseManager):
        self.original = original
        self.root = original.user_db_path.parent / 'profiles'
        self.root.mkdir(exist_ok=True)
        index_path = self.root / 'index.db'
        if index_path.exists():
            err = check_sqlite_health(index_path, require_non_empty=True)
            if err:
                raise ProfileCorruptionError(f'档案索引文件损坏：{err}')
        self.lock = threading.RLock()
        with closing(self.connect()) as c, c:
            c.execute('''CREATE TABLE IF NOT EXISTS profiles(
                id TEXT PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE UNIQUE, kind TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 0)''')
            c.execute('''CREATE TABLE IF NOT EXISTS onboarding_meta(
                key TEXT PRIMARY KEY, value TEXT NOT NULL)''')
            # The original profile may have been explicitly deleted after migration.
            c.execute("""INSERT INTO profiles SELECT 'experiment','实验档案','experiment',1
                         WHERE NOT EXISTS (SELECT 1 FROM profiles)""")

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        with closing(self.connect()) as c:
            row = c.execute('SELECT value FROM onboarding_meta WHERE key=?', (key,)).fetchone()
            return str(row[0]) if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self.lock, closing(self.connect()) as c, c:
            c.execute(
                'INSERT INTO onboarding_meta(key, value) VALUES(?, ?) '
                'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                (key, str(value)),
            )

    def has_interrupted_restores(self) -> list[str]:
        if not self.root.is_dir():
            return []
        root_resolved = self.root.resolve()
        found: list[str] = []
        for child in self.root.iterdir():
            if not child.name.startswith('.building-'):
                continue
            try:
                if _is_reparse_point(child) or not child.is_dir():
                    continue
                if not child.resolve().is_relative_to(root_resolved):
                    continue
                found.append(child.name)
            except OSError:
                continue
        return sorted(found)

    def cleanup_interrupted_restores(self) -> int:
        with self.lock:
            root_resolved = self.root.resolve()
            removed = 0
            for name in self.has_interrupted_restores():
                target = self.root / name
                try:
                    if _is_reparse_point(target) or not target.is_dir():
                        continue
                    if not target.resolve().is_relative_to(root_resolved):
                        continue
                    shutil.rmtree(target)
                    removed += 1
                except OSError:
                    continue
            return removed

    def validate_profile_files(self, key: str) -> tuple[bool, str]:
        if not any(r['id'] == key for r in self.list()):
            return False, '档案不存在'
        if key != 'experiment':
            if not re.fullmatch('[0-9a-f]{32}', key):
                return False, '档案标识无效'
            folder = self.root / key
            user_db = folder / 'user.db'
            seed_db = folder / 'seed.db'
            if not user_db.is_file() or not seed_db.is_file():
                return False, '档案文件缺失，未创建空库覆盖原档案'
            for path, req in (
                (user_db, True),
                (seed_db, True),
                (folder / 'user.db.relations.db', False),
                (folder / 'roots.db', False),
            ):
                err = check_sqlite_health(path, require_non_empty=req)
                if err:
                    return False, err
            return True, ''
        orig = self.original
        if orig.user_db_path.exists():
            require_non_empty = orig.relations_db_path.exists() or orig.seed_db_path.exists()
            err = check_sqlite_health(orig.user_db_path, require_non_empty=require_non_empty)
            if err:
                return False, err
        for path in (orig.seed_db_path, orig.relations_db_path, orig.roots_db_path):
            err = check_sqlite_health(path, require_non_empty=False)
            if err:
                return False, err
        return True, ''

    def inspect_onboarding_state(self, key: str, db: DatabaseManager) -> dict:
        from app.core import book_upgrade, wordbook_catalog

        profiles = self.list()
        profile = next((r for r in profiles if r['id'] == key), None)
        completed = self.get_meta('completed') == '1'
        has_longterm = any(r['kind'] == 'longterm' for r in profiles)
        interrupted_restores = self.has_interrupted_restores()
        pending_upgrade = book_upgrade.pending_upgrade_state(db)
        legacy_mixed = wordbook_catalog.detect_legacy_mixed_books(db)

        custom_entries = 0
        seed_entries = 0
        review_count = 0
        batch_count = 0
        non_personal_books = 0
        uninstalled_books = 0
        with db._connect_user() as conn:
            custom_entries = int(conn.execute('SELECT count(*) FROM custom_entries').fetchone()[0])
            review_count = int(conn.execute('SELECT count(*) FROM review_logs').fetchone()[0])
            batch_count = int(conn.execute('SELECT count(*) FROM import_batches').fetchone()[0])
            non_personal_books = int(
                conn.execute("SELECT count(*) FROM books WHERE kind!='personal' AND uninstalled=0").fetchone()[0]
            )
            uninstalled_books = int(conn.execute('SELECT count(*) FROM books WHERE uninstalled=1').fetchone()[0])
        if db.seed_db_path.is_file() and db.seed_db_path.stat().st_size > 0:
            try:
                with db._connect_seed() as sconn:
                    seed_entries = int(sconn.execute('SELECT count(*) FROM entries').fetchone()[0])
            except sqlite3.Error:
                seed_entries = 0
        total_entries = custom_entries + seed_entries

        is_fresh = (
            not completed
            and not has_longterm
            and len(profiles) == 1
            and key == 'experiment'
            and total_entries == 0
            and review_count == 0
            and batch_count == 0
            and non_personal_books == 0
        )
        if pending_upgrade is not None:
            state = 'interrupted_upgrade'
        elif is_fresh and interrupted_restores:
            state = 'interrupted_restore'
        elif is_fresh:
            state = 'fresh'
        elif total_entries == 0 and (uninstalled_books > 0 or batch_count > 0 or review_count > 0):
            state = 'cleared_books'
        elif total_entries == 0:
            state = 'empty_books'
        else:
            state = 'ready'

        return {
            'state': state,
            'needs_onboarding': state in ('fresh', 'interrupted_restore'),
            'completed': completed,
            'profile': profile,
            'profiles_count': len(profiles),
            'has_longterm': has_longterm,
            'total_entries': total_entries,
            'interrupted_restores': interrupted_restores,
            'pending_upgrade': pending_upgrade,
            'legacy_mixed_books': legacy_mixed,
            'runtime_mode': paths.RUNTIME_MODE,
            'data_dir': str(db.user_db_path.parent),
        }

    def connect(self):
        c = sqlite3.connect(self.root/'index.db',timeout=10)
        c.row_factory = sqlite3.Row
        return c

    def list(self):
        with closing(self.connect()) as c:
            return [dict(row) for row in c.execute('SELECT * FROM profiles ORDER BY rowid')]

    def current(self):
        return next(row for row in self.list() if row['active'])

    def database(self, key):
        if not any(r['id']==key for r in self.list()):
            raise ValueError('档案不存在')
        if key=='experiment':
            return self.original
        if not re.fullmatch('[0-9a-f]{32}', key):
            raise ValueError('档案不存在')
        folder = self.root/key
        if not (folder/'user.db').is_file() or not (folder/'seed.db').is_file():
            raise ValueError('档案文件缺失，未创建空库覆盖原档案')
        return self._database(folder)

    def _database(self, folder: Path):
        return DatabaseManager(folder/'seed.db',folder/'user.db',self.original.seeds_dir,
                              roots_db_path=folder/'roots.db')

    def create(self, name, kind='longterm', archive=None):
        name = name.strip()
        if not 1<=len(name)<=32 or not name.isprintable() or kind not in ('experiment','longterm'):
            raise ValueError('请填写 1–32 个可见字符和有效的档案类型')
        with self.lock, closing(self.connect()) as c, c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute('SELECT 1 FROM profiles WHERE name=?',(name,)).fetchone():
                raise ValueError('已有同名档案，请换一个名字')
            key = uuid.uuid4().hex
            with TemporaryDirectory(dir=self.root,prefix='.building-') as tmp:
                folder = Path(tmp)/'profile'
                db = self._database(folder)
                db.init_all()
                if archive is not None:
                    from app.core.archive import restore
                    restore(db,archive)
                # Publish only a fully initialized directory; never replace a profile.
                folder.rename(self.root/key)
            c.execute('INSERT INTO profiles VALUES(?,?,?,0)',(key,name,kind))
            return dict(id=key,name=name,kind=kind,active=0)

    def activate(self,key):
        with self.lock, closing(self.connect()) as c, c:
            c.execute('BEGIN IMMEDIATE')
            if not c.execute('SELECT 1 FROM profiles WHERE id=?',(key,)).fetchone():
                raise ValueError('档案不存在')
            c.execute('UPDATE profiles SET active=(id=?)',(key,))

    def _owned_paths(self, key):
        if key != 'experiment':
            if not re.fullmatch('[0-9a-f]{32}', key):
                raise ValueError('档案标识无效')
            yield self.root / key, True
            return
        # The pre-profile installation shares both parents with other data.
        # Never move either parent, the profile index, or the old backups directory.
        db = self.original
        for path in (db.user_db_path, db.relations_db_path, db.seed_db_path,
                     db.roots_db_path, db.seed_db_path.parent / 'extensions.db'):
            for suffix in ('', '-wal', '-shm', '-journal'):
                yield path.with_name(path.name + suffix), False
        yield db.user_db_path.parent / 'audio_cache', True

    def delete(self, key, confirm_name, *, current):
        """Detach the inactive profile before purging; rollback moves on index failure."""
        with self.lock, closing(self.connect()) as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT * FROM profiles WHERE id=?', (key,)).fetchone()
            if row is None:
                raise ValueError('档案不存在，请刷新页面')
            if key == current or row['active']:
                raise ValueError('不能删除当前档案，请先切换到要保留的档案')
            if not c.execute('SELECT 1 FROM profiles WHERE id=? AND active=1', (current,)).fetchone():
                raise ValueError('当前档案已变更，请重新打开应用')
            if row['name'] != confirm_name:
                raise ValueError('输入的档案名不匹配，未删除')
            if self.root.resolve() != self.root.absolute():
                raise ValueError('档案目录已重定向，已停止删除')
            paths = []
            for path, directory in self._owned_paths(key):
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    continue
                expected = stat.S_ISDIR if directory else stat.S_ISREG
                if (not expected(info.st_mode) or path.resolve() != path.absolute()
                        or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    raise ValueError('档案路径异常，已停止删除')
                paths.append(path)
            # Use a private staging directory on the same volume. No file is erased
            # until the index commit succeeds, even if a later rename is blocked.
            staging = self.root / ('.deleting-' + uuid.uuid4().hex)
            staging.mkdir()
            moved = []
            try:
                for path in paths:
                    dest = staging / f'{len(moved)}-{path.name}'
                    path.rename(dest)
                    moved.append((path, dest))
                c.execute('DELETE FROM profiles WHERE id=?', (key,))
                c.commit()
            except BaseException:
                for path, dest in reversed(moved):
                    dest.rename(path)
                staging.rmdir()
                raise
            try:
                shutil.rmtree(staging)
            except OSError:
                return {'deleted': key, 'cleanup_pending': staging.name}
            return {'deleted': key, 'cleanup_pending': None}
