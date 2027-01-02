"""Bind an entire request to one profile. Switching creates a new local app and page token."""
from __future__ import annotations

import ctypes
import os
import secrets
import shutil
import sqlite3
import sys
import threading
import time
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import SpooledTemporaryFile
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app import __version__, paths
from app.audio.manager import AudioManager
from app.core import legacy_migration
from app.core.database import DatabaseManager
from app.core.profiles import ProfileCorruptionError, Profiles
from app.plugins.registry import registry


def _data_root_for(original: DatabaseManager) -> Path:
    if original.user_db_path == paths.USER_DB_PATH:
        return paths.DATA_DIR
    return original.user_db_path.parent


def _profile_audio_dirs(db: DatabaseManager, original: DatabaseManager) -> dict:
    if original.user_db_path == paths.USER_DB_PATH:
        is_experiment = db.user_db_path == original.user_db_path
        if is_experiment:
            rec_dir = paths.RECORDINGS_DIR / 'experiment'
            legacy = [paths.RECORDINGS_DIR, paths.USER_DATA_DIR / 'audio_cache']
        else:
            rec_dir = db.user_db_path.parent / 'recordings'
            legacy = [db.user_db_path.parent / 'audio_cache']
        return {
            'cache_dir': paths.CACHE_DIR / 'audio',
            'recordings_dir': rec_dir,
            'legacy_cache_dirs': tuple(legacy),
            'config_path': paths.AUDIO_CONFIG_PATH,
            'components_dir': paths.COMPONENTS_DIR,
        }
    parent = db.user_db_path.parent
    orig_parent = original.user_db_path.parent
    return {
        'cache_dir': parent / 'cache' / 'audio',
        'recordings_dir': parent / 'recordings',
        'legacy_cache_dirs': (parent / 'audio_cache',),
        'config_path': orig_parent / 'audio.json',
        'components_dir': orig_parent / 'components',
    }


def _open_folder_in_os(target: Path) -> None:
    resolved = Path(target).resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    if sys.platform != 'win32':
        raise ValueError(f'请手动打开数据目录：{resolved}')
    try:
        os.startfile(str(resolved))  # type: ignore[attr-defined]
    except OSError as exc:
        raise ValueError(f'无法打开文件夹，请手动前往：{resolved}') from exc


def _pick_folder_windows_ctypes(title: str = '选择旧版 Engel 文件夹') -> str:
    class _BROWSEINFOW(ctypes.Structure):
        _fields_ = [
            ('hwndOwner', ctypes.c_void_p),
            ('pidlRoot', ctypes.c_void_p),
            ('pszDisplayName', ctypes.c_wchar_p),
            ('lpszTitle', ctypes.c_wchar_p),
            ('ulFlags', ctypes.c_uint),
            ('lpfn', ctypes.c_void_p),
            ('lParam', ctypes.c_ssize_t),
            ('iImage', ctypes.c_int),
        ]

    ole32 = ctypes.windll.ole32
    shell32 = ctypes.windll.shell32
    shell32.SHBrowseForFolderW.argtypes = [ctypes.POINTER(_BROWSEINFOW)]
    shell32.SHBrowseForFolderW.restype = ctypes.c_void_p
    shell32.SHGetPathFromIDListW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    shell32.SHGetPathFromIDListW.restype = ctypes.c_int
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]

    coinit_res = ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
    buf = ctypes.create_unicode_buffer(32768)
    info = _BROWSEINFOW()
    info.lpszTitle = title
    info.ulFlags = 0x0001 | 0x0040  # BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE
    try:
        pidl = shell32.SHBrowseForFolderW(ctypes.byref(info))
        if not pidl:
            return ''
        try:
            ok = shell32.SHGetPathFromIDListW(pidl, buf)
            return buf.value if ok else ''
        finally:
            ole32.CoTaskMemFree(pidl)
    finally:
        if coinit_res in (0, 1):
            ole32.CoUninitialize()


def _pick_folder_dialog() -> str:
    try:
        import webview  # type: ignore

        windows = getattr(webview, 'windows', None) or []
        if windows:
            win = windows[0]
            file_dialog = getattr(webview, 'FileDialog', None)
            mode = getattr(file_dialog, 'FOLDER', None) if file_dialog is not None else None
            if mode is None:
                mode = getattr(webview, 'FOLDER_DIALOG', None)
            if mode is not None:
                result = win.create_file_dialog(mode)
                if result:
                    return str(result[0])
                return ''
    except Exception:
        pass
    if sys.platform == 'win32':
        holder: dict[str, str] = {'path': ''}

        def _run() -> None:
            try:
                holder['path'] = _pick_folder_windows_ctypes()
            except Exception:
                holder['path'] = ''

        worker = threading.Thread(target=_run, daemon=True)
        worker.start()
        worker.join(timeout=180)
        return holder['path']
    return ''


def _default_profile_name(store: Profiles | None, requested: str | None) -> str:
    if requested and requested.strip():
        return requested.strip()
    existing = {r['name'].casefold() for r in store.list()} if store is not None else set()
    base = '我的学习'
    if base.casefold() not in existing:
        return base
    idx = 2
    while True:
        candidate = f'{base} {idx}'
        if candidate.casefold() not in existing:
            return candidate
        idx += 1


class ProfileInput(BaseModel):
    name: str
    kind: str = 'longterm'


class ProfileDeletion(BaseModel):
    confirm_name: str


class OnboardingFreshInput(BaseModel):
    name: str | None = None
    lang: str = 'en'


class OnboardingCustomInput(BaseModel):
    name: str | None = None


class LegacyInspectInput(BaseModel):
    source_path: str


class LegacyApplyInput(BaseModel):
    source_path: str
    profiles: list[dict[str, Any]] = Field(default_factory=list)
    copy_models: bool = True
    copy_recordings: bool = True
    stage_audio_config: bool = False
    activate_profile: bool = False


class ConfirmAudioConfigInput(BaseModel):
    expected_sha256: str = ''
    activate: bool = False


class Router:
    def __init__(self, app, host):
        self.app, self.host = app, host

    async def __call__(self, scope, receive, send):
        # In-flight requests finish against their original database, never a new one.
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        with self.host.request_lock:
            current = self.host.current
            key = current.state.profile_id
            method = scope.get('method', 'GET').upper()
            path = scope.get('path', '')
            blocked = (
                key in self.host.upgrading
                and (method not in ('GET', 'HEAD', 'OPTIONS') or path == '/api/session/next')
            )
            if not blocked:
                self.host.in_flight[key] += 1
        if blocked:
            response = JSONResponse({'detail': '正在升级词书，请稍候完成后再操作'}, status_code=409)
            return await response(scope, receive, send)
        try:
            target = self.app if current is self.host.first else current
            await target(scope, receive, send)
        finally:
            with self.host.request_lock:
                self.host.in_flight[key] -= 1
                if not self.host.in_flight[key]:
                    del self.host.in_flight[key]
                self.host.upgrade_cond.notify_all()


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
        self.original = original
        self.factory = factory
        self.frontend = frontend
        self.data_root = _data_root_for(original)
        self.request_lock = threading.Lock()
        self.upgrade_cond = threading.Condition(self.request_lock)
        self.upgrading: set[str] = set()
        self.in_flight = Counter()
        self.audio: dict[str, AudioManager] = {}
        default_models_dir = (
            None if original.user_db_path == paths.USER_DB_PATH else (original.user_db_path.parent / 'models')
        )
        self.models_dir = audio.models_dir if audio is not None else default_models_dir
        self.store: Profiles | None = None
        self.recovery_detail: str = ''
        try:
            self.store = Profiles(original)
            active = self.store.current()
            active_id = active['id']
            ok, err = self.store.validate_profile_files(active_id)
            if not ok:
                raise ProfileCorruptionError(err)
            self.audio['experiment'] = audio or AudioManager(
                models_dir=self.models_dir, **_profile_audio_dirs(original, original)
            )
            self.models_dir = self.audio['experiment'].models_dir
            self.first = self.current = self.build(active_id, token)
        except (ProfileCorruptionError, ValueError, sqlite3.DatabaseError, OSError) as exc:
            self.recovery_detail = str(exc) or '档案文件损坏或缺失'
            self.first = self.current = self._build_recovery_app(token, self.recovery_detail)
        self.first.add_middleware(Router, host=self)

    def _safe_profile_list(self) -> list[dict[str, Any]]:
        if self.store is None:
            return []
        try:
            return self.store.list()
        except (sqlite3.Error, OSError):
            return []

    def _ensure_store_for_recovery(self) -> Profiles:
        if self.store is not None:
            return self.store
        profiles_dir = self.original.user_db_path.parent / 'profiles'
        profiles_dir.mkdir(parents=True, exist_ok=True)
        index_path = profiles_dir / 'index.db'
        if index_path.exists():
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
            for suffix in ('', '-wal', '-shm', '-journal'):
                part = index_path.with_name(index_path.name + suffix)
                if part.exists():
                    dest = index_path.with_name(f'index.db.corrupted-{stamp}{suffix}')
                    shutil.move(str(part), str(dest))
        self.store = Profiles(self.original)
        return self.store

    def _switch_to_profile(self, target_id: str, old_key: str | None = None) -> None:
        assert self.store is not None
        ok, err = self.store.validate_profile_files(target_id)
        if not ok:
            raise ValueError(err)
        new_app = self.build(target_id)
        self.store.activate(target_id)
        if old_key and old_key in self.audio:
            self.audio[old_key].cancel_pending()
        with self.request_lock:
            self.current = new_app

    def _build_recovery_app(self, token: str | None, detail: str) -> FastAPI:
        tok = token or secrets.token_urlsafe(24)
        fe_dir = self.frontend or paths.FRONTEND_DIR
        app = FastAPI(title='Engel (Recovery)', version=__version__)
        app.state.profile_id = '__recovery__'
        app.state.is_current = lambda: self.current is app
        app.state.profiles = self.store
        app.state.token = tok

        @app.middleware('http')
        async def token_auth_middleware(request: Request, call_next):
            path = request.url.path
            if path.startswith('/api/') and path != '/api/health':
                req_token = request.headers.get('X-Engel-Token')
                token_ok = False
                if req_token:
                    try:
                        token_ok = secrets.compare_digest(req_token.encode('utf-8'), tok.encode('utf-8'))
                    except Exception:
                        token_ok = False
                if not token_ok:
                    return JSONResponse(status_code=403, content={'detail': '无效的本地会话令牌（X-Engel-Token）'})
            return await call_next(request)

        @app.get('/api/health')
        def health():
            return {'status': 'ok', 'app': 'Engel', 'version': __version__, 'recovery': True}

        @app.get('/api/ready', include_in_schema=False)
        async def ready():
            return {'status': 'ready', 'recovery': True}

        @app.get('/api/onboarding/state')
        def onboarding_state():
            return {
                'state': 'corrupted',
                'needs_onboarding': True,
                'detail': detail,
                'profiles': self._safe_profile_list(),
                'runtime_mode': paths.RUNTIME_MODE,
                'data_dir': str(self.data_root),
                'pending_audio_config': legacy_migration.pending_audio_config_status(self.data_root),
            }

        @app.get('/api/profiles')
        def profiles():
            return {'current': None, 'items': self._safe_profile_list(), 'corrupted': True, 'detail': detail}

        @app.post('/api/profiles/{target}/activate')
        def switch(target: str):
            with errors():
                if self.store is None:
                    raise ValueError('档案索引已损坏，请从备份恢复或新建档案')
                with self.store.lock:
                    if self.current is not app:
                        raise HTTPException(409, '当前档案已切换，请刷新页面')
                    self._switch_to_profile(target)
                return {'current': target}

        @app.post('/api/onboarding/restore')
        @app.post('/api/profiles/restore')
        async def restore(request: Request, name: str, kind: str = 'longterm', activate: bool = True):
            from app.core.archive import LIMIT
            with errors(), SpooledTemporaryFile(max_size=8 << 20) as buf:
                async for block in request.stream():
                    if buf.tell() + len(block) > LIMIT:
                        raise HTTPException(413, '档案超过大小上限')
                    buf.write(block)
                buf.seek(0)
                store = self._ensure_store_for_recovery()
                created = await run_in_threadpool(store.create, name, kind, buf)
                store.set_meta('completed', '1')
                if activate:
                    with store.lock:
                        self._switch_to_profile(created['id'])
                return created

        @app.post('/api/onboarding/start-custom')
        def start_custom(req: OnboardingCustomInput):
            with errors():
                store = self._ensure_store_for_recovery()
                target_name = _default_profile_name(store, req.name)
                created = store.create(target_name, 'longterm')
                store.set_meta('completed', '1')
                with store.lock:
                    self._switch_to_profile(created['id'])
                return {'profile': created, 'switched': True}

        @app.post('/api/legacy-migration/inspect')
        def legacy_inspect(req: LegacyInspectInput):
            with errors():
                return legacy_migration.inspect_legacy_folder(req.source_path, self.data_root, self.store)

        @app.post('/api/legacy-migration/apply')
        def legacy_apply(req: LegacyApplyInput):
            with errors():
                store = self._ensure_store_for_recovery()
                res = legacy_migration.apply_legacy_migration(
                    req.source_path,
                    target_data_dir=self.data_root,
                    target_profiles=store,
                    models_dir=self.models_dir or (paths.MODELS_DIR if self.original.user_db_path == paths.USER_DB_PATH else self.data_root / 'models'),
                    recordings_dir=paths.RECORDINGS_DIR if self.original.user_db_path == paths.USER_DB_PATH else self.data_root / 'recordings',
                    selected_profiles=req.profiles,
                    copy_models=req.copy_models,
                    copy_recordings=req.copy_recordings,
                    stage_audio_config=req.stage_audio_config,
                )
                if res['migrated_profiles']:
                    store.set_meta('completed', '1')
                    if req.activate_profile:
                        with store.lock:
                            self._switch_to_profile(res['preferred_profile'])
                            res['activated_profile'] = res['preferred_profile']
                return res

        @app.post('/api/system/open-data-dir')
        def open_data_dir():
            with errors():
                _open_folder_in_os(self.data_root)
                return {'ok': True, 'path': str(self.data_root)}

        @app.post('/api/system/pick-folder')
        def pick_folder():
            return {'path': _pick_folder_dialog()}

        @app.get('/api/cover')
        @app.get('/api/settings')
        @app.get('/api/books')
        def blocked():
            return JSONResponse(status_code=503, content={'detail': detail, 'state': 'corrupted'})

        @app.get('/', response_class=HTMLResponse)
        def serve_index() -> HTMLResponse:
            index_path = fe_dir / 'index.html'
            if not index_path.exists():
                return HTMLResponse('<h1>Engel frontend not found</h1>', status_code=404)
            html = index_path.read_text(encoding='utf-8')
            injected = f'<meta name="engel-token" content="{tok}">'
            if '</head>' in html:
                html = html.replace('</head>', f'  {injected}\n</head>', 1)
            else:
                html = injected + html
            return HTMLResponse(html, headers={'Cache-Control': 'no-store'})

        @app.get('/favicon.ico', include_in_schema=False)
        def serve_favicon_ico() -> Response:
            icon_path = fe_dir / 'favicon.ico'
            return FileResponse(icon_path, media_type='image/x-icon') if icon_path.is_file() else Response(status_code=404)

        @app.get('/favicon.png', include_in_schema=False)
        def serve_favicon_png() -> Response:
            icon_path = fe_dir / 'favicon.png'
            return FileResponse(icon_path, media_type='image/png') if icon_path.is_file() else Response(status_code=404)

        if (fe_dir / 'css').exists():
            app.mount('/css', StaticFiles(directory=str(fe_dir / 'css')), name='css')
        if (fe_dir / 'js').exists():
            app.mount('/js', StaticFiles(directory=str(fe_dir / 'js')), name='js')
        return app

    @contextmanager
    def acquire_upgrade_lock(self, key: str, timeout: float = 5.0, *, background=False):
        deadline = time.monotonic() + timeout
        with self.upgrade_cond:
            if key in self.upgrading:
                raise HTTPException(409, '正在升级词书，请勿重复操作')
            self.upgrading.add(key)
            while self.in_flight[key] > (0 if background else 1):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.upgrading.discard(key)
                    self.upgrade_cond.notify_all()
                    raise HTTPException(409, '仍有学习请求未完成，请稍后重试')
                self.upgrade_cond.wait(remaining)
        try:
            yield
        finally:
            with self.upgrade_cond:
                self.upgrading.discard(key)
                self.upgrade_cond.notify_all()

    def build(self,key,token=None):
        db = self.store.database(key)
        if key not in self.audio:
            self.audio[key] = AudioManager(models_dir=self.models_dir, **_profile_audio_dirs(db, self.original))
        app = self.factory(db,token,self.frontend,self.audio[key])
        app.state.profile_id = key
        app.state.is_current = lambda: self.current is app
        app.state.profiles = self.store
        app.state.upgrade_guard = lambda: self.acquire_upgrade_lock(key)
        app.state.background_upgrade_guard = lambda: self.acquire_upgrade_lock(key, background=True)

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
                    self.audio[key].cancel_pending()
                    with self.request_lock:
                        self.current = new
                return {'current':target}

        @app.delete('/api/profiles/{target}')
        def delete(target: str, req: ProfileDeletion):
            with self.store.lock, errors():
                if self.current is not app:
                    raise HTTPException(409, '当前档案已切换，请刷新页面')
                if target == key:
                    raise HTTPException(400, '不能删除当前档案，请先切换到要保留的档案')
                with self.request_lock:
                    if self.in_flight[target]:
                        raise HTTPException(409, '该档案仍有操作未完成，请稍后重试')
                manager = self.audio.get(target)
                if manager and manager.has_background_work():
                    raise HTTPException(409, '该档案仍在处理语音，请稍后重试')
                result = self.store.delete(target, req.confirm_name, current=key)
                removed_audio = self.audio.pop(target, None)
                if removed_audio and hasattr(removed_audio, 'shutdown'):
                    removed_audio.shutdown()
                return result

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

        @app.get('/api/onboarding/state')
        def onboarding_state():
            with errors():
                state = self.store.inspect_onboarding_state(key, db)
                state['pending_audio_config'] = legacy_migration.pending_audio_config_status(self.data_root)
                return state

        @app.post('/api/onboarding/start-fresh')
        def onboarding_start_fresh(req: OnboardingFreshInput):
            if not registry.has(req.lang):
                raise HTTPException(400, f'未安装该语种插件：{req.lang}')
            with self.store.lock, errors():
                if self.current is not app:
                    raise HTTPException(409, '当前档案已切换，请刷新页面')
                target_name = _default_profile_name(self.store, req.name)
                created = self.store.create(target_name, 'longterm')
                new_db = self.store.database(created['id'])
                new_db.save_setting_values({'current_lang': req.lang, 'active_langs': [req.lang]})
                self.store.set_meta('completed', '1')
                self._switch_to_profile(created['id'], old_key=key)
                return {'profile': created, 'switched': True, 'lang': req.lang}

        @app.post('/api/onboarding/start-custom')
        def onboarding_start_custom(req: OnboardingCustomInput):
            with self.store.lock, errors():
                if self.current is not app:
                    raise HTTPException(409, '当前档案已切换，请刷新页面')
                target_name = _default_profile_name(self.store, req.name)
                created = self.store.create(target_name, 'longterm')
                self.store.set_meta('completed', '1')
                self._switch_to_profile(created['id'], old_key=key)
                return {'profile': created, 'switched': True}

        @app.post('/api/onboarding/restore')
        async def onboarding_restore(request: Request, name: str, kind: str = 'longterm', activate: bool = True):
            from app.core.archive import LIMIT
            with errors(), SpooledTemporaryFile(max_size=8 << 20) as buf:
                async for block in request.stream():
                    if buf.tell() + len(block) > LIMIT:
                        raise HTTPException(413, '档案超过大小上限')
                    buf.write(block)
                buf.seek(0)
                created = await run_in_threadpool(self.store.create, name, kind, buf)
                self.store.set_meta('completed', '1')
                if activate:
                    with self.store.lock:
                        if self.current is not app:
                            raise HTTPException(409, '当前档案已切换，请刷新页面')
                        self._switch_to_profile(created['id'], old_key=key)
                return {'profile': created, 'switched': activate}

        @app.post('/api/onboarding/cleanup-interrupted')
        def onboarding_cleanup_interrupted():
            with errors():
                return {'removed': self.store.cleanup_interrupted_restores()}

        @app.post('/api/onboarding/dismiss')
        def onboarding_dismiss():
            with errors():
                self.store.set_meta('completed', '1')
                return {'ok': True}

        @app.post('/api/legacy-migration/inspect')
        def legacy_inspect(req: LegacyInspectInput):
            with errors():
                return legacy_migration.inspect_legacy_folder(req.source_path, self.data_root, self.store)

        @app.post('/api/legacy-migration/apply')
        def legacy_apply(req: LegacyApplyInput):
            with errors():
                res = legacy_migration.apply_legacy_migration(
                    req.source_path,
                    target_data_dir=self.data_root,
                    target_profiles=self.store,
                    models_dir=self.models_dir or (paths.MODELS_DIR if self.original.user_db_path == paths.USER_DB_PATH else self.data_root / 'models'),
                    recordings_dir=self.audio[key].recordings_dir,
                    selected_profiles=req.profiles,
                    copy_models=req.copy_models,
                    copy_recordings=req.copy_recordings,
                    stage_audio_config=req.stage_audio_config,
                )
                if res['migrated_profiles']:
                    self.store.set_meta('completed', '1')
                    if req.activate_profile:
                        with self.store.lock:
                            if self.current is app:
                                self._switch_to_profile(res['preferred_profile'], old_key=key)
                                res['activated_profile'] = res['preferred_profile']
                return res

        @app.get('/api/legacy-migration/pending-audio-config')
        def pending_audio_config():
            return {'pending': legacy_migration.pending_audio_config_status(self.data_root)}

        @app.post('/api/legacy-migration/confirm-audio-config')
        def confirm_audio_config(req: ConfirmAudioConfigInput):
            with errors():
                result = legacy_migration.confirm_pending_audio_config(
                    self.data_root,
                    self.audio[key].config_path,
                    expected_sha256=req.expected_sha256,
                    activate=req.activate,
                )
                result['audio_status'] = self.audio[key].get_status()
                return result

        @app.post('/api/system/open-data-dir')
        def open_data_dir():
            with errors():
                _open_folder_in_os(self.data_root)
                return {'ok': True, 'path': str(self.data_root)}

        @app.post('/api/system/pick-folder')
        def pick_folder():
            return {'path': _pick_folder_dialog()}

        return app


def desktop_app(factory,db=None,session_token=None,frontend_dir=None,audio_manager=None):
    return Desktop(factory,db or DatabaseManager(),session_token,frontend_dir,audio_manager).first
