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

from app.core.database import DatabaseManager


class Profiles:
    def __init__(self, original: DatabaseManager):
        self.original = original
        self.root = original.user_db_path.parent / 'profiles'
        self.root.mkdir(exist_ok=True)
        self.lock = threading.RLock()
        with closing(self.connect()) as c, c:
            c.execute('''CREATE TABLE IF NOT EXISTS profiles(
                id TEXT PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE UNIQUE, kind TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 0)''')
            # The original profile may have been explicitly deleted after migration.
            c.execute("""INSERT INTO profiles SELECT 'experiment','实验档案','experiment',1
                         WHERE NOT EXISTS (SELECT 1 FROM profiles)""")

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
