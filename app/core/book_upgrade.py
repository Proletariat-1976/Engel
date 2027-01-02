"""Safe multi-book installation and upgrades with write lock, backup, rollback, and progress."""
from __future__ import annotations

import hashlib
import json
import threading
import uuid
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from app.core import archive, catalog, wordbook_catalog
from app.core.exchange import MAX_BOOK_BYTES, decode_book_package

MARKER_NAME = 'upgrade_in_progress.json'
MAX_BATCH_PACKAGES = 32
_BATCH_LOCK = threading.Lock()
_BATCH_JOBS: dict[str, dict[str, Any]] = {}


def _job_key(db) -> str:
    return str(db.user_db_path.resolve())


def get_batch_job(db) -> dict[str, Any]:
    with _BATCH_LOCK:
        job = _BATCH_JOBS.get(_job_key(db))
        return dict(job) if job else {
            'state': 'idle',
            'total': 0,
            'completed': 0,
            'current_title': '',
            'error': '',
            'result': None,
        }


def _set_batch_job(db, **updates: Any) -> None:
    key = _job_key(db)
    with _BATCH_LOCK:
        cur = _BATCH_JOBS.setdefault(key, {
            'state': 'idle',
            'total': 0,
            'completed': 0,
            'current_title': '',
            'error': '',
            'result': None,
        })
        cur.update(updates)


def _marker_path(db) -> Path:
    return db.user_db_path.parent / MARKER_NAME


def _json_canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')


def pending_upgrade_state(db) -> dict[str, Any] | None:
    path = _marker_path(db)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            raise ValueError('升级标记格式无效')
    except (OSError, ValueError):
        return {'valid': False, 'marker_path': str(path), 'backup_exists': False}
    backup = Path(data.get('backup_path') or '')
    return {
        'valid': True,
        'marker_path': str(path),
        'started_at': data.get('started_at', ''),
        'backup_path': str(backup) if backup else '',
        'backup_exists': bool(data.get('backup_path')) and backup.is_file(),
        'targets': data.get('targets', []),
        'completed': data.get('completed', []),
    }


def dismiss_upgrade_marker(db) -> bool:
    path = _marker_path(db)
    if not path.is_file():
        return False
    path.unlink(missing_ok=True)
    return True


def verify_external_official_authenticity(raw: bytes, meta: dict[str, Any], wordbooks_dir: Path | None = None) -> None:
    """Reject external .vbook files that spoof an official catalog book_uid with mismatched SHA-256."""
    uid = meta.get('book_uid')
    if not isinstance(uid, str) or not uid.strip():
        return
    official = wordbook_catalog.catalog_by_uid(wordbooks_dir).get(uid)
    if official is None:
        return
    wordbook_catalog.check_min_app_version(official.get('min_app_version'))
    actual_sha = hashlib.sha256(raw).hexdigest().lower()
    if actual_sha != official['sha256'].lower():
        raise ValueError(
            f'外部词书声称使用官方书号「{uid}」，但文件 SHA-256 与官方清单不符，已拒绝导入或覆盖官方词书'
        )


def _resolve_packages(packages: list[dict[str, Any]], wordbooks_dir: Path | None) -> list[dict[str, Any]]:
    if not packages:
        raise ValueError('请至少选择一本词书包')
    if len(packages) > MAX_BATCH_PACKAGES:
        raise ValueError(f'单次最多处理 {MAX_BATCH_PACKAGES} 本词书包')
    resolved: list[dict[str, Any]] = []
    seen_uids: set[str] = set()
    for index, item in enumerate(packages, start=1):
        manifest_min_ver = ''
        if 'official_uid' in item and item['official_uid']:
            meta_item, raw = wordbook_catalog.load_verified_package(item['official_uid'], wordbooks_dir)
            manifest_min_ver = str(meta_item.get('min_app_version') or '')
            label = meta_item['file']
            is_external = False
        elif 'data' in item:
            raw = item['data']
            if not isinstance(raw, (bytes, bytearray)):
                raise ValueError(f'第 {index} 个词书包内容无效')
            raw = bytes(raw)
            if len(raw) > MAX_BOOK_BYTES:
                raise ValueError(f'第 {index} 个词书包超过大小限制')
            label = str(item.get('filename') or f'package-{index}.vbook')
            is_external = True
        else:
            raise ValueError(f'第 {index} 项缺少 official_uid 或 data')
        decoded = decode_book_package(raw)
        meta = decoded[0]
        if is_external:
            verify_external_official_authenticity(raw, meta, wordbooks_dir)
        wordbook_catalog.check_min_app_version(manifest_min_ver or meta.get('min_app_version'))
        if not decoded[2] and decoded[3] is None:
            decoded_arg = decoded[:2]
        else:
            decoded_arg = decoded
        uid = meta['book_uid']
        is_roots_only = bool(decoded[3] and not decoded[1] and not decoded[2])
        if not is_roots_only:
            if uid in seen_uids:
                raise ValueError(f'批处理包含重复的词书标识：{uid}')
            seen_uids.add(uid)
        resolved.append({
            'label': label,
            'decoded': decoded_arg,
            'meta': meta,
            'roots_only': is_roots_only,
            'manifest_min_app_version': manifest_min_ver,
        })
    return resolved


def _create_backup(db) -> Path:
    folder = db.user_db_path.parent / 'backups'
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    dest = folder / f'pre-upgrade-{stamp}-{uuid.uuid4().hex[:8]}.vprofile'
    partial = dest.with_suffix('.partial')
    try:
        with archive.export(db) as stream, partial.open('wb') as out:
            while chunk := stream.read(256 * 1024):
                out.write(chunk)
        if partial.stat().st_size == 0:
            raise ValueError('升级前备份文件为空')
        partial.replace(dest)
    finally:
        partial.unlink(missing_ok=True)
    return dest


def _write_marker(db, payload: dict[str, Any]) -> Path:
    path = _marker_path(db)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix('.json.partial')
    try:
        partial.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)
    return path


def _preview_one(db, entry: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    meta = entry['meta']
    decoded = entry['decoded']
    lang = meta['lang']
    plan = catalog.preview(db, '', lang, None, decoded=decoded, prefer_package_target=True, revise_fields=None)
    return plan, plan['can_revise_fields']


def _preview_resolved(db, resolved: list[dict[str, Any]]) -> tuple[dict[str, Any], list[tuple[dict[str, Any], bool]]]:
    items: list[dict[str, Any]] = []
    cached_plans: list[tuple[dict[str, Any], bool]] = []
    digest = hashlib.sha256()
    pending = pending_upgrade_state(db)
    can_apply = pending is None
    pending_error = '检测到上次词书升级未完成，请先回退或确认清除提示后再执行新的批量操作' if pending is not None else ''
    seen_recognition_titles: set[tuple[str, str]] = set()
    for entry in resolved:
        meta = entry['meta']
        item_info: dict[str, Any] = {
            'label': entry['label'],
            'book_uid': meta['book_uid'],
            'title': meta['title'],
            'lang': meta['lang'],
            'incoming_version': meta.get('version', ''),
            'installed_version': '',
            'action': 'roots_only' if entry['roots_only'] else 'create',
            'entry_count': len(entry['decoded'][1]),
            'expected_new': 0,
            'expected_existing': 0,
            'blocked_count': 0,
            'warnings': [],
            'revise_fields': False,
            'error': '',
        }
        try:
            wordbook_catalog.check_min_app_version(entry.get('manifest_min_app_version') or meta.get('min_app_version'))
            plan, revise_fields = _preview_one(db, entry)
            cached_plans.append((plan, revise_fields))
            target = plan.get('target_book') or {}
            if entry['roots_only']:
                item_info['action'] = 'roots_only'
            elif target.get('action') == 'create':
                item_info['action'] = 'create'
            else:
                item_info['action'] = 'upgrade'
            mode = str(meta.get('study_mode') or 'recall')
            if item_info['action'] == 'create' and mode == 'recognition':
                tkey = (meta['lang'], meta['title'].strip().casefold())
                if tkey in seen_recognition_titles:
                    item_info['error'] = f"同批次存在同名的认读词书「{meta['title']}」，请先修改书名或分批导入"
                    can_apply = False
                seen_recognition_titles.add(tkey)
            item_info['target_book'] = target
            item_info['installed_version'] = plan.get('installed_version', '')
            item_info['blocked_count'] = plan.get('blocked_count', 0)
            item_info['warnings'] = plan.get('warnings', [])
            item_info['revise_fields'] = revise_fields
            item_info['expected_new'] = sum(1 for row in plan.get('entries', []) if not row.get('_blocked') and row.get('_pick') == 'new')
            item_info['expected_existing'] = sum(1 for row in plan.get('entries', []) if not row.get('_blocked') and row.get('_is_duplicate'))
            digest.update(_json_canonical([meta['book_uid'], revise_fields, plan['fingerprint']]))
            if item_info['blocked_count'] > 0:
                can_apply = False
        except ValueError as exc:
            cached_plans.append(({}, False))
            item_info['error'] = str(exc)
            can_apply = False
        items.append(item_info)
    result = {
        'can_apply': can_apply,
        'fingerprint': digest.hexdigest(),
        'items': items,
        'pending_upgrade': pending,
    }
    if pending_error:
        result['pending_error'] = pending_error
    return result, cached_plans


def preview_batch(
    db,
    packages: list[dict[str, Any]],
    *,
    wordbooks_dir: Path | None = None,
) -> dict[str, Any]:
    resolved = _resolve_packages(packages, wordbooks_dir)
    result, _plans = _preview_resolved(db, resolved)
    return result


def apply_batch(
    db,
    packages: list[dict[str, Any]],
    *,
    fingerprint: str = '',
    skip_stage0: bool = False,
    initial_enabled: bool | None = None,
    wordbooks_dir: Path | None = None,
    upgrade_guard: Callable[[], Any] | None = None,
    _hook_before_book: Callable[[int, str], None] | None = None,
    _simulate_crash: bool = False,
    _track_job: bool = False,
) -> dict[str, Any]:
    if not fingerprint:
        raise ValueError('请先预览要批量导入或升级的词书')
    guard = upgrade_guard() if upgrade_guard is not None else nullcontext()
    with guard:
        resolved = _resolve_packages(packages, wordbooks_dir)
        # All nested catalog writes reuse the same connection. Keep the portable
        # backup for crash recovery only: it omits machine-local settings.
        with db._write_lock:
            if pending_upgrade_state(db) is not None:
                raise ValueError('检测到上次词书升级未完成，请先回退或确认清除提示后再执行新的批量操作')
            preview, cached_plans = _preview_resolved(db, resolved)
            if not preview['can_apply']:
                raise ValueError('批量预检发现冲突或错误，已停止执行且未改动当前档案')
            if preview['fingerprint'] != fingerprint:
                raise ValueError('词书内容或档案状态已变化，请重新预览后再确认')
            backup = _create_backup(db)
            targets = [item['book_uid'] for item in preview['items']]
            marker = {
                'started_at': datetime.now(timezone.utc).isoformat(),
                'backup_path': str(backup),
                'targets': targets,
                'completed': [],
            }
            _write_marker(db, marker)
            results: list[dict[str, Any]] = []
            if _track_job:
                _set_batch_job(db, state='running', total=len(resolved), completed=0, current_title='正在准备备份与校验…', error='', result=None)
            try:
                with db.study_transaction():
                    for idx, (entry, preview_item, cached_plan) in enumerate(zip(resolved, preview['items'], cached_plans)):
                        if _track_job:
                            _set_batch_job(db, completed=idx, current_title=entry['meta']['title'])
                        if _hook_before_book is not None:
                            _hook_before_book(idx, entry['meta']['book_uid'])
                        plan, revise_fields = cached_plan if idx == 0 else _preview_one(db, entry)
                        if plan.get('blocked_count', 0) > 0:
                            raise ValueError(f"{entry['meta']['title']} 存在冲突，已停止升级")
                        out = catalog.commit(
                            db, '', entry['meta']['lang'], None, decoded=entry['decoded'],
                            fingerprint=plan['fingerprint'], skip_duplicates=True,
                            skip_stage0=skip_stage0, revise_fields=revise_fields,
                            prefer_package_target=True,
                        )
                        out.pop('_words', None)
                        if initial_enabled is False and preview_item['action'] == 'create' and out.get('book_id'):
                            with db._connect_user(write=True) as conn:
                                conn.execute('UPDATE books SET enabled=0 WHERE id=?', (out['book_id'],))
                        results.append({
                            'book_uid': entry['meta']['book_uid'], 'title': entry['meta']['title'],
                            'action': preview_item['action'], **out,
                        })
                        marker['completed'].append(entry['meta']['book_uid'])
                        _write_marker(db, marker)
            except BaseException as exc:
                if _simulate_crash:
                    msg = f'批量升级中断：{exc}。已保留升级前备份 {backup}，重启或点击回退可恢复'
                    if _track_job:
                        _set_batch_job(db, state='failed', error=msg, current_title='')
                    raise ValueError(msg) from exc
                try:
                    dismiss_upgrade_marker(db)
                    msg = f'批量升级失败，已自动回滚至升级前状态：{exc}'
                except BaseException as rb_exc:
                    msg = f'批量升级失败（{exc}），自动回滚未完成（{rb_exc}）。已保留升级前备份 {backup}，请点击回退恢复'
                if _track_job:
                    _set_batch_job(db, state='failed', error=msg, current_title='')
                raise ValueError(msg) from exc
            dismiss_upgrade_marker(db)
            payload = {
                'ok': True,
                'backup_path': str(backup),
                'results': results,
            }
            if _track_job:
                _set_batch_job(db, state='completed', completed=len(resolved), current_title='全部完成', error='', result=payload)
            return payload


def start_batch_job(
    db,
    packages: list[dict[str, Any]],
    *,
    fingerprint: str = '',
    skip_stage0: bool = False,
    initial_enabled: bool | None = None,
    wordbooks_dir: Path | None = None,
    upgrade_guard: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    if not fingerprint:
        raise ValueError('请先预览要批量导入或升级的词书')
    if pending_upgrade_state(db) is not None:
        raise ValueError('检测到上次词书升级未完成，请先回退或确认清除提示后再执行新的批量操作')
    with _BATCH_LOCK:
        cur = _BATCH_JOBS.get(_job_key(db))
        if cur and cur.get('state') == 'running':
            raise ValueError('已有正在进行的批量词书任务，请稍候完成')
        _BATCH_JOBS[_job_key(db)] = {
            'state': 'running',
            'total': len(packages),
            'completed': 0,
            'current_title': '正在预检词书…',
            'error': '',
            'result': None,
        }

    def _runner() -> None:
        try:
            apply_batch(
                db,
                packages,
                fingerprint=fingerprint,
                skip_stage0=skip_stage0,
                initial_enabled=initial_enabled,
                wordbooks_dir=wordbooks_dir,
                upgrade_guard=upgrade_guard,
                _track_job=True,
            )
        except BaseException as exc:
            _set_batch_job(db, state='failed', error=str(exc), current_title='')

    threading.Thread(target=_runner, daemon=True, name='Engel Wordbook Batch').start()
    return get_batch_job(db)
