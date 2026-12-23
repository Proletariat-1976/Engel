"""Bind an entire request to one profile. Switching creates a new local app and page token."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from tempfile import SpooledTemporaryFile

from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.audio.manager import AudioManager
from app.core.database import DatabaseManager
from app.core.profiles import Profiles


class ProfileInput(BaseModel):
    name: str
    kind: str = 'longterm'


class Router:
    def __init__(self, app, host):
        self.app, self.host = app, host

    async def __call__(self, scope, receive, send):
        # In-flight requests finish against their original database, never a new one.
        current = self.host.current
        target = self.app if current is self.host.first or scope['type']!='http' else current
        await target(scope,receive,send)


@contextmanager
def errors():
    try:
        yield
    except ValueError as exc:
        raise HTTPException(400,str(exc)) from exc
    except (OSError,sqlite3.Error) as exc:
        raise HTTPException(409,'读写档案失败，请检查文件与磁盘空间；当前档案未被替换') from exc


class Desktop:
    def __init__(self, factory, original, token, frontend, audio):
        self.store = Profiles(original)
        self.factory = factory
        self.frontend = frontend
        self.audio = { 'experiment': audio or AudioManager(cache_dir=original.user_db_path.parent/'audio_cache') }
        self.first = self.current = self.build(self.store.current()['id'],token)
        self.first.add_middleware(Router,host=self)

    def build(self,key,token=None):
        db = self.store.database(key)
        if key not in self.audio:
            self.audio[key] = AudioManager(cache_dir=db.user_db_path.parent/'audio_cache')
        app = self.factory(db,token,self.frontend,self.audio[key])
        app.state.profile_id = key
        app.state.is_current = lambda: self.current is app
        app.state.profiles = self.store

        @app.get('/api/profiles')
        def profiles():
            return {'current':key,'items':self.store.list()}

        @app.post('/api/profiles')
        def create(req: ProfileInput):
            with errors():
                return self.store.create(req.name,req.kind)

        @app.post('/api/profiles/{target}/activate')
        def switch(target: str):
            with self.store.lock, errors():
                if self.current is not app:
                    raise HTTPException(409,'当前档案已切换，请刷新页面')
                if target!=key:
                    new = self.build(target)
                    self.store.activate(target)
                    self.current = new
                return {'current':target}

        @app.get('/api/profiles/backup')
        def backup():
            from app.core.archive import export
            with errors():
                stream = export(db)
            def chunks():
                with stream:
                    while block := stream.read(256*1024):
                        yield block
            return StreamingResponse(chunks(),media_type='application/octet-stream',
                headers={'Content-Disposition':'attachment; filename="study.vprofile"','Cache-Control':'no-store'})

        @app.post('/api/profiles/restore')
        async def restore(request: Request,name: str,kind: str='longterm'):
            from app.core.archive import LIMIT
            with errors(), SpooledTemporaryFile(max_size=8<<20) as buf:
                async for block in request.stream():
                    if buf.tell()+len(block)>LIMIT:
                        raise HTTPException(413,'档案超过大小上限')
                    buf.write(block)
                buf.seek(0)
                return await run_in_threadpool(self.store.create,name,kind,buf)

        return app


def desktop_app(factory,db=None,session_token=None,frontend_dir=None,audio_manager=None):
    return Desktop(factory,db or DatabaseManager(),session_token,frontend_dir,audio_manager).first
