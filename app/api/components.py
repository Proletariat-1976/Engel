"""HTTP endpoints for the lightweight Engel 1.2.0 extension component center."""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

from app.core.components import ComponentManager


class ComponentInstallReq(BaseModel):
    confirmed: bool = False


def _safe_path(value, fallback: Path) -> Path:
    if isinstance(value, (str, os.PathLike)):
        return Path(value)
    return fallback


def register_components(app: FastAPI, database, audio) -> ComponentManager:
    base_dir = database.user_db_path.parent
    cache_raw = getattr(audio, 'cache_dir', None)
    cache_parent = Path(cache_raw).parent if isinstance(cache_raw, (str, os.PathLike)) else (base_dir / 'cache')
    manager = ComponentManager(
        components_dir=_safe_path(getattr(audio, 'components_dir', None), base_dir / 'components'),
        models_dir=_safe_path(getattr(audio, 'models_dir', None), base_dir / 'models'),
        cache_dir=cache_parent,
        extensions_path=database.seed_db_path.with_name('extensions.db'),
        audio=audio,
    )
    app.state.components = manager

    @app.get('/api/components')
    def list_components():
        return manager.list_components()

    @app.get('/api/components/job')
    def component_job():
        return {'job': manager.get_job()}

    @app.post('/api/components/job/cancel')
    def cancel_component_job():
        return {'ok': True, 'job': manager.cancel_job()}

    @app.post('/api/components/{component_id}/install')
    def install_component(component_id: str, req: ComponentInstallReq):
        settings = database.get_settings()
        try:
            job = manager.start_install(
                component_id,
                confirmed=req.confirmed,
                proxy_url=settings.proxy_url,
            )
            return {'ok': True, 'job': job}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post('/api/components/{component_id}/upload')
    async def upload_component_file(component_id: str, filename: str, request: Request):
        from tempfile import SpooledTemporaryFile
        from app.core.components import _MAX_UPLOAD_BYTES
        with SpooledTemporaryFile(max_size=8 << 20) as buf:
            async for chunk in request.stream():
                if buf.tell() + len(chunk) > _MAX_UPLOAD_BYTES:
                    raise HTTPException(413, '本地文件超过 512 MiB 上限')
                buf.write(chunk)
            buf.seek(0)
            try:
                return manager.accept_local_file(component_id, filename, buf)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc

    @app.post('/api/components/{component_id}/verify')
    def verify_component(component_id: str):
        try:
            result = manager.self_test(component_id)
            return {'ok': True, 'verified': result}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.delete('/api/components/{component_id}')
    def uninstall_component(component_id: str):
        try:
            return manager.uninstall(component_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    return manager
