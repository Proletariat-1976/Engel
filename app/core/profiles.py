"""Local learning profiles. The original files remain the experiment profile in place."""
from __future__ import annotations

import sqlite3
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
            c.execute("INSERT OR IGNORE INTO profiles VALUES('experiment','实验档案','experiment',1)")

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
        if key=='experiment':
            return self.original
        if not any(r['id']==key for r in self.list()) or uuid.UUID(hex=key).hex!=key:
            raise ValueError('档案不存在')
        folder = self.root/key
        if not (folder/'user.db').is_file() or not (folder/'seed.db').is_file():
            raise ValueError('档案文件缺失，未创建空库覆盖原档案')
        return self._database(folder)

    def _database(self, folder: Path):
        return DatabaseManager(folder/'seed.db',folder/'user.db',self.original.seeds_dir)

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
        with closing(self.connect()) as c, c:
            c.execute('BEGIN IMMEDIATE')
            if not c.execute('SELECT 1 FROM profiles WHERE id=?',(key,)).fetchone():
                raise ValueError('档案不存在')
            c.execute('UPDATE profiles SET active=(id=?)',(key,))
