"""Read-only inspection and copy-only migration from legacy Engel folders."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
from contextlib import closing
from pathlib import Path
from tempfile import SpooledTemporaryFile
from typing import Any

from app.audio.manager import _validate_lang
from app.core import archive
from app.core.catalog import extensions
from app.core.database import DatabaseManager
from app.core.profiles import Profiles, check_sqlite_health
from app.core.wordbook_catalog import detect_legacy_mixed_books

PENDING_AUDIO_CONFIG_NAME = 'audio.migrated.pending.json'
MAX_AUDIO_CONFIG_BYTES = 65536
ALLOWED_AUDIO_EXTS = frozenset({'.wav', '.ogg', '.mp3', '.flac', '.m4a'})
ALLOWED_MODEL_EXTS = frozenset({
    '.onnx', '.bin', '.npz', '.argosmodel', '.model', '.txt', '.json', '.spm', '.vocab',
})
_SQLITE_SIDE_SUFFIXES = ('', '-wal', '-shm', '-journal')
_HEX_PROFILE_RE = re.compile(r'^[0-9a-f]{32}$')


def _is_reparse(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return True
    if stat.S_ISLNK(info.st_mode):
        return True
    reparse_flag = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x0400)
    return bool(getattr(info, 'st_file_attributes', 0) & reparse_flag)


def _is_safe_regular_file(root: Path, path: Path) -> bool:
    try:
        if _is_reparse(path):
            return False
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            return False
        return path.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


def _has_legacy_markers(folder: Path) -> bool:
    return (
        (folder / 'user').is_dir()
        or (folder / 'models').is_dir()
        or (folder / 'audio.json').is_file()
    )


def _resolve_legacy_root(source_path: str | Path, target_data_dir: Path) -> tuple[Path, Path]:
    raw = str(source_path or '').strip()
    if not raw:
        raise ValueError('请选择旧版 Engel 文件夹或 data 目录')
    candidate = Path(raw).expanduser()
    if not candidate.exists():
        raise ValueError('所选文件夹不存在')
    if _is_reparse(candidate) or not candidate.is_dir():
        raise ValueError('请选择真实的普通文件夹（不支持符号链接）')
    src_root = candidate.resolve()
    data_child = src_root / 'data'
    if data_child.is_dir() and not _is_reparse(data_child) and _has_legacy_markers(data_child):
        src_data = data_child.resolve()
    elif _has_legacy_markers(src_root):
        src_data = src_root
    else:
        raise ValueError('所选目录中未发现旧版 Engel 数据（缺少 user/、models/ 或 audio.json）')

    target_resolved = Path(target_data_dir).resolve()
    if (
        src_data == target_resolved
        or src_data.is_relative_to(target_resolved)
        or target_resolved.is_relative_to(src_data)
    ):
        raise ValueError('源目录与当前数据目录重叠，已拒绝迁移以防自我覆盖')
    return src_root, src_data


def _copy_file_atomic(src: Path, dest: Path) -> bool:
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(f'.{dest.name}.partial-{os.getpid()}')
    try:
        with src.open('rb') as reader, partial.open('wb') as writer:
            shutil.copyfileobj(reader, writer, length=256 * 1024)
        partial.replace(dest)
        return True
    finally:
        partial.unlink(missing_ok=True)


def _copy_db_family(src_db: Path, dst_dir: Path, dst_name: str, allowed_root: Path) -> bool:
    if not src_db.exists() or not _is_safe_regular_file(allowed_root, src_db):
        return False
    dst_dir.mkdir(parents=True, exist_ok=True)
    for suffix in _SQLITE_SIDE_SUFFIXES:
        src_part = src_db.with_name(src_db.name + suffix)
        if src_part.exists() and _is_safe_regular_file(allowed_root, src_part):
            shutil.copy2(src_part, dst_dir / (dst_name + suffix))
    return True


def _suggest_name(original_name: str, used_names: set[str]) -> str:
    base = (original_name or '旧版档案').strip()[:32] or '旧版档案'
    if base.casefold() not in used_names:
        used_names.add(base.casefold())
        return base
    suffix_idx = 1
    while True:
        suffix = ' (旧版)' if suffix_idx == 1 else f' (旧版 {suffix_idx})'
        trimmed = base[: max(1, 32 - len(suffix))].rstrip()
        candidate = f'{trimmed}{suffix}'
        if candidate.casefold() not in used_names:
            used_names.add(candidate.casefold())
            return candidate
        suffix_idx += 1


def _read_audio_config_info(src_data: Path) -> dict[str, Any]:
    cfg = src_data / 'audio.json'
    if not cfg.exists() or not _is_safe_regular_file(src_data, cfg):
        return {'present': False, 'valid': False, 'sha256': '', 'preview': {}, 'error': ''}
    try:
        raw = cfg.read_bytes()
    except OSError as exc:
        return {'present': True, 'valid': False, 'sha256': '', 'preview': {}, 'error': str(exc)}
    if len(raw) > MAX_AUDIO_CONFIG_BYTES:
        return {
            'present': True,
            'valid': False,
            'sha256': hashlib.sha256(raw).hexdigest(),
            'preview': {},
            'error': 'audio.json 超过 64 KiB 上限',
        }
    sha256 = hashlib.sha256(raw).hexdigest()
    try:
        parsed = json.loads(raw.decode('utf-8-sig'))
        if not isinstance(parsed, dict):
            raise ValueError('顶层必须是 JSON 对象')
    except (UnicodeDecodeError, ValueError) as exc:
        return {'present': True, 'valid': False, 'sha256': sha256, 'preview': {}, 'error': f'格式无效：{exc}'}
    preview: dict[str, dict[str, Any]] = {}
    for lang, spec in parsed.items():
        if isinstance(spec, dict):
            cmd = spec.get('command')
            timeout = spec.get('timeout')
            preview[str(lang)] = {
                'command': [str(part) for part in cmd] if isinstance(cmd, list) else cmd,
                'timeout': timeout,
            }
        else:
            preview[str(lang)] = {'command': spec, 'timeout': None}
    return {'present': True, 'valid': True, 'sha256': sha256, 'preview': preview, 'error': ''}


def _profile_sources(src_data: Path) -> list[dict[str, Any]]:
    user_dir = src_data / 'user'
    lex_dir = src_data / 'lexicons'
    index_db = user_dir / 'profiles' / 'index.db'
    entries: list[dict[str, Any]] = []

    if index_db.is_file() and _is_safe_regular_file(src_data, index_db):
        with tempfile.TemporaryDirectory(prefix='engel-leg-idx-') as tmp:
            tmp_dir = Path(tmp)
            if _copy_db_family(index_db, tmp_dir, 'index.db', src_data):
                temp_idx = tmp_dir / 'index.db'
                if check_sqlite_health(temp_idx, require_non_empty=True) is None:
                    with closing(sqlite3.connect(str(temp_idx), timeout=5.0)) as conn:
                        conn.row_factory = sqlite3.Row
                        try:
                            rows = conn.execute('SELECT id, name, kind, active FROM profiles ORDER BY rowid').fetchall()
                        except sqlite3.Error:
                            rows = []
                    for row in rows:
                        pid = str(row['id'])
                        if pid == 'experiment':
                            entries.append({
                                'id': pid,
                                'name': str(row['name']),
                                'kind': str(row['kind']) if row['kind'] in ('experiment', 'longterm') else 'longterm',
                                'active': bool(row['active']),
                                'user_db': user_dir / 'user_data.db',
                                'seed_db': lex_dir / 'lexicon_seed.db',
                                'relations_db': user_dir / 'user_data.db.relations.db',
                                'roots_db': user_dir / 'roots.db',
                                'extensions_db': lex_dir / 'extensions.db',
                            })
                        elif _HEX_PROFILE_RE.fullmatch(pid):
                            folder = user_dir / 'profiles' / pid
                            entries.append({
                                'id': pid,
                                'name': str(row['name']),
                                'kind': str(row['kind']) if row['kind'] in ('experiment', 'longterm') else 'longterm',
                                'active': bool(row['active']),
                                'user_db': folder / 'user.db',
                                'seed_db': folder / 'seed.db',
                                'relations_db': folder / 'user.db.relations.db',
                                'roots_db': folder / 'roots.db',
                                'extensions_db': folder / 'extensions.db',
                            })
                    if entries:
                        return entries

    # Pre-profile single-database layout
    legacy_user = user_dir / 'user_data.db'
    if legacy_user.is_file() and _is_safe_regular_file(src_data, legacy_user):
        entries.append({
            'id': 'experiment',
            'name': '旧版档案',
            'kind': 'longterm',
            'active': True,
            'user_db': legacy_user,
            'seed_db': lex_dir / 'lexicon_seed.db',
            'relations_db': user_dir / 'user_data.db.relations.db',
            'roots_db': user_dir / 'roots.db',
            'extensions_db': lex_dir / 'extensions.db',
        })
    return entries


def _inspect_profile_copy(src_data: Path, item: dict[str, Any]) -> dict[str, Any]:
    user_db: Path = item['user_db']
    seed_db: Path = item['seed_db']
    if not user_db.is_file() or not _is_safe_regular_file(src_data, user_db):
        return {
            'healthy': False,
            'error': '未找到档案主数据库',
            'entry_count': 0,
            'review_count': 0,
            'book_count': 0,
            'has_legacy_mixed': False,
        }
    with tempfile.TemporaryDirectory(prefix='engel-leg-scan-') as tmp:
        tmp_dir = Path(tmp)
        _copy_db_family(user_db, tmp_dir, 'user.db', src_data)
        tmp_user = tmp_dir / 'user.db'
        err = check_sqlite_health(tmp_user, require_non_empty=True)
        if err:
            return {
                'healthy': False,
                'error': err,
                'entry_count': 0,
                'review_count': 0,
                'book_count': 0,
                'has_legacy_mixed': False,
            }
        seed_entries = 0
        if seed_db.is_file() and _is_safe_regular_file(src_data, seed_db):
            _copy_db_family(seed_db, tmp_dir, 'seed.db', src_data)
            tmp_seed = tmp_dir / 'seed.db'
            if check_sqlite_health(tmp_seed, require_non_empty=False) is None and tmp_seed.stat().st_size > 0:
                try:
                    with closing(sqlite3.connect(str(tmp_seed), timeout=5.0)) as sconn:
                        if sconn.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='entries'"
                        ).fetchone():
                            seed_entries = int(sconn.execute('SELECT count(*) FROM entries').fetchone()[0])
                except sqlite3.Error:
                    seed_entries = 0

        custom_entries = 0
        review_count = 0
        book_count = 0
        has_legacy_mixed = False
        try:
            with closing(sqlite3.connect(str(tmp_user), timeout=5.0)) as uconn:
                uconn.row_factory = sqlite3.Row
                tables = {
                    str(r[0])
                    for r in uconn.execute("SELECT name FROM sqlite_master WHERE type='table'")
                }
                if 'custom_entries' in tables:
                    custom_entries = int(uconn.execute('SELECT count(*) FROM custom_entries').fetchone()[0])
                if 'review_logs' in tables:
                    review_count = int(uconn.execute('SELECT count(*) FROM review_logs').fetchone()[0])
                if 'books' in tables:
                    book_count = int(
                        uconn.execute('SELECT count(*) FROM books WHERE uninstalled=0').fetchone()[0]
                    )
                    if 'import_batches' in tables:
                        mixed_row = uconn.execute(
                            """SELECT 1 FROM books b
                               JOIN import_batches i ON json_extract(i.payload, '$.book_id')=b.id
                               WHERE b.kind='personal' AND b.uninstalled=0
                                 AND json_extract(i.payload, '$.metadata.book_uid') IS NOT NULL
                                 AND trim(json_extract(i.payload, '$.metadata.book_uid')) != ''
                               LIMIT 1"""
                        ).fetchone()
                        has_legacy_mixed = mixed_row is not None
        except sqlite3.Error as exc:
            return {
                'healthy': False,
                'error': f'读取档案统计失败：{exc}',
                'entry_count': 0,
                'review_count': 0,
                'book_count': 0,
                'has_legacy_mixed': False,
            }
        return {
            'healthy': True,
            'error': '',
            'entry_count': custom_entries + seed_entries,
            'review_count': review_count,
            'book_count': book_count,
            'has_legacy_mixed': has_legacy_mixed,
        }


def _iter_model_files(src_data: Path):
    models_root = src_data / 'models'
    if not models_root.is_dir() or _is_reparse(models_root):
        return
    for root, dirs, files in os.walk(models_root, followlinks=False):
        root_path = Path(root)
        dirs[:] = [d for d in sorted(dirs) if not _is_reparse(root_path / d)]
        for fname in sorted(files):
            fp = root_path / fname
            if fp.suffix.lower() not in ALLOWED_MODEL_EXTS:
                continue
            if not _is_safe_regular_file(models_root, fp):
                continue
            rel = fp.relative_to(models_root)
            yield fp, rel


def _iter_audio_in_dir(base: Path):
    if not base.is_dir() or _is_reparse(base):
        return
    for lang_dir in sorted(base.iterdir()):
        if _is_reparse(lang_dir) or not lang_dir.is_dir():
            continue
        lang = lang_dir.name
        try:
            _validate_lang(lang)
        except ValueError:
            continue
        for fp in sorted(lang_dir.iterdir()):
            if not _is_safe_regular_file(base, fp):
                continue
            if fp.suffix.lower() not in ALLOWED_AUDIO_EXTS:
                continue
            if fp.name.lower().endswith('_kokoro.wav'):
                continue
            yield fp, lang, fp.name


def _profile_audio_dirs_for(src_data: Path, pid: str) -> list[Path]:
    if pid == 'experiment':
        return [
            src_data / 'recordings' / 'experiment',
            src_data / 'user' / 'audio_cache',
        ]
    folder = src_data / 'user' / 'profiles' / pid
    return [
        folder / 'recordings',
        folder / 'audio_cache',
    ]


def _iter_legacy_audio_files(src_data: Path):
    """Yield every protected legacy audio file across all profiles without silent cross-profile dedup."""
    roots: list[Path] = []
    rec_root = src_data / 'recordings'
    if rec_root.is_dir() and not _is_reparse(rec_root):
        roots.append(rec_root)
        exp_rec = rec_root / 'experiment'
        if exp_rec.is_dir() and not _is_reparse(exp_rec):
            roots.append(exp_rec)
    shared_cache = src_data / 'user' / 'audio_cache'
    if shared_cache.is_dir() and not _is_reparse(shared_cache):
        roots.append(shared_cache)
    prof_root = src_data / 'user' / 'profiles'
    if prof_root.is_dir() and not _is_reparse(prof_root):
        for child in sorted(prof_root.iterdir()):
            if _is_reparse(child) or not child.is_dir():
                continue
            for sub in ('recordings', 'audio_cache'):
                candidate = child / sub
                if candidate.is_dir() and not _is_reparse(candidate):
                    roots.append(candidate)

    for base in roots:
        yield from _iter_audio_in_dir(base)


def _sha256_path(path: Path) -> str:
    with path.open('rb') as fh:
        return hashlib.file_digest(fh, 'sha256').hexdigest()


def _copy_audio_into(src_bases: list[Path], dest_root: Path, warnings: list[str], label: str) -> tuple[int, int]:
    copied = 0
    skipped = 0
    dest_root.mkdir(parents=True, exist_ok=True)
    for base in src_bases:
        for fp, lang, fname in _iter_audio_in_dir(base):
            dest = dest_root / lang / fname
            try:
                if dest.exists():
                    if _sha256_path(dest) != _sha256_path(fp):
                        warnings.append(
                            f'录音同名冲突未覆盖（{label} · {lang}/{fname}），目标已有不同内容的文件'
                        )
                    skipped += 1
                    continue
                _copy_file_atomic(fp, dest)
                copied += 1
            except OSError as exc:
                skipped += 1
                warnings.append(f'录音复制失败（{label} · {lang}/{fname}）：{exc}')
    return copied, skipped


def inspect_legacy_folder(
    source_path: str | Path,
    target_data_dir: Path,
    target_profiles: Profiles | None,
) -> dict[str, Any]:
    """Read-only scan of a legacy Engel installation or data directory."""
    src_root, src_data = _resolve_legacy_root(source_path, target_data_dir)
    used_names = (
        {row['name'].casefold() for row in target_profiles.list()}
        if target_profiles is not None
        else set()
    )
    profiles_out: list[dict[str, Any]] = []
    for item in _profile_sources(src_data):
        stats = _inspect_profile_copy(src_data, item)
        suggested = _suggest_name(item['name'], used_names) if stats['healthy'] else item['name']
        profiles_out.append({
            'id': item['id'],
            'name': item['name'],
            'suggested_name': suggested,
            'kind': item['kind'],
            'active': item['active'],
            **stats,
        })

    model_count = 0
    model_bytes = 0
    for fp, _rel in _iter_model_files(src_data):
        try:
            model_count += 1
            model_bytes += int(fp.stat().st_size)
        except OSError:
            continue

    rec_count = 0
    rec_bytes = 0
    for fp, _lang, _name in _iter_legacy_audio_files(src_data):
        try:
            rec_count += 1
            rec_bytes += int(fp.stat().st_size)
        except OSError:
            continue

    audio_cfg = _read_audio_config_info(src_data)
    return {
        'source_root': str(src_root),
        'source_data_dir': str(src_data),
        'profiles': profiles_out,
        'models': {
            'count': model_count,
            'bytes': model_bytes,
            'mb': round(model_bytes / (1024 * 1024), 2),
        },
        'recordings': {
            'count': rec_count,
            'bytes': rec_bytes,
            'mb': round(rec_bytes / (1024 * 1024), 2),
        },
        'audio_config': audio_cfg,
    }


def apply_legacy_migration(
    source_path: str | Path,
    *,
    target_data_dir: Path,
    target_profiles: Profiles,
    models_dir: Path,
    recordings_dir: Path,
    selected_profiles: list[dict[str, Any]],
    copy_models: bool = True,
    copy_recordings: bool = True,
    stage_audio_config: bool = False,
) -> dict[str, Any]:
    """Copy selected profiles/resources from a legacy folder without touching source files."""
    _src_root, src_data = _resolve_legacy_root(source_path, target_data_dir)
    target_data = Path(target_data_dir)
    target_data.mkdir(parents=True, exist_ok=True)
    sources = {item['id']: item for item in _profile_sources(src_data)}

    migrated_profiles: list[dict[str, Any]] = []
    preferred_id = None
    warnings: list[str] = []
    copied_recordings = 0
    skipped_recordings = 0
    for req in selected_profiles:
        pid = str(req.get('id') or '').strip()
        target_name = str(req.get('target_name') or req.get('name') or '').strip()
        kind = str(req.get('kind') or 'longterm')
        if kind not in ('experiment', 'longterm'):
            kind = 'longterm'
        if pid not in sources:
            raise ValueError(f'旧目录中未找到档案：{pid}')
        if not target_name:
            raise ValueError('请为待迁移的档案填写新名称')
        item = sources[pid]
        with tempfile.TemporaryDirectory(dir=target_data, prefix='.legacy-migrate-') as tmp:
            tmp_dir = Path(tmp)
            if not _copy_db_family(item['user_db'], tmp_dir, 'user.db', src_data):
                raise ValueError(f'档案 {item["name"]} 缺少主数据库')
            _copy_db_family(item['seed_db'], tmp_dir, 'seed.db', src_data)
            _copy_db_family(item['relations_db'], tmp_dir, 'user.db.relations.db', src_data)
            _copy_db_family(item['roots_db'], tmp_dir, 'roots.db', src_data)
            _copy_db_family(item['extensions_db'], tmp_dir, 'extensions.db', src_data)
            temp_db = DatabaseManager(
                tmp_dir / 'seed.db',
                tmp_dir / 'user.db',
                tmp_dir / 'seeds',
                relations_db_path=tmp_dir / 'user.db.relations.db',
                roots_db_path=tmp_dir / 'roots.db',
            )
            temp_db.init_all()
            extensions(temp_db)
            with archive.export(temp_db) as stream, SpooledTemporaryFile(max_size=8 << 20) as buf:
                while chunk := stream.read(256 * 1024):
                    buf.write(chunk)
                buf.seek(0)
                created = target_profiles.create(target_name, kind, buf)
            new_db = target_profiles.database(created['id'])
            if item['active'] or preferred_id is None:
                preferred_id = created['id']
            prof_rec_copied = 0
            prof_rec_skipped = 0
            if copy_recordings:
                prof_rec_root = new_db.user_db_path.parent / 'recordings'
                prof_rec_copied, prof_rec_skipped = _copy_audio_into(
                    _profile_audio_dirs_for(src_data, pid),
                    prof_rec_root,
                    warnings,
                    created['name'],
                )
                copied_recordings += prof_rec_copied
                skipped_recordings += prof_rec_skipped
            mixed = detect_legacy_mixed_books(new_db)
            if mixed:
                titles = '、'.join(m['title'] for m in mixed)
                warnings.append(f'档案「{created["name"]}」含历史混装词书（{titles}），已原样保留，未强行拆书')
            migrated_profiles.append({
                **created,
                'legacy_mixed_books': mixed,
                'copied_recordings': prof_rec_copied,
                'skipped_recordings': prof_rec_skipped,
            })

    copied_models = 0
    skipped_models = 0
    if copy_models:
        models_target = Path(models_dir)
        models_target.mkdir(parents=True, exist_ok=True)
        for fp, rel in _iter_model_files(src_data):
            dest = models_target / rel
            try:
                if dest.exists() and not _is_reparse(dest) and dest.stat().st_size == fp.stat().st_size:
                    skipped_models += 1
                    continue
                _copy_file_atomic(fp, dest)
                copied_models += 1
            except OSError as exc:
                warnings.append(f'模型复制失败（{rel.as_posix()}）：{exc}')

    if copy_recordings and not selected_profiles:
        c, s = _copy_audio_into(
            [src_data / 'recordings', src_data / 'user' / 'audio_cache'],
            Path(recordings_dir),
            warnings,
            '默认目录',
        )
        copied_recordings += c
        skipped_recordings += s
    elif copy_recordings and (src_data / 'recordings').is_dir():
        top_target = (
            target_profiles.database(preferred_id).user_db_path.parent / 'recordings'
            if migrated_profiles else Path(recordings_dir)
        )
        c, s = _copy_audio_into([src_data / 'recordings'], top_target, warnings, '共享录音目录')
        copied_recordings += c
        skipped_recordings += s

    pending_audio: dict[str, Any] | None = None
    if stage_audio_config:
        cfg_src = src_data / 'audio.json'
        if cfg_src.is_file() and _is_safe_regular_file(src_data, cfg_src):
            raw = cfg_src.read_bytes()
            if len(raw) > MAX_AUDIO_CONFIG_BYTES:
                raise ValueError('旧版 audio.json 超过 64 KiB 上限，已跳过')
            pending_path = target_data / PENDING_AUDIO_CONFIG_NAME
            partial = pending_path.with_name(f'.{PENDING_AUDIO_CONFIG_NAME}.partial')
            try:
                partial.write_bytes(raw)
                partial.replace(pending_path)
            finally:
                partial.unlink(missing_ok=True)
            pending_audio = pending_audio_config_status(target_data)

    return {
        'ok': True,
        'migrated_profiles': migrated_profiles,
        'preferred_profile': preferred_id,
        'copied_models': copied_models,
        'skipped_models': skipped_models,
        'copied_recordings': copied_recordings,
        'skipped_recordings': skipped_recordings,
        'pending_audio_config': pending_audio,
        'warnings': warnings,
    }


def pending_audio_config_status(target_data_dir: Path) -> dict[str, Any] | None:
    pending_path = Path(target_data_dir) / PENDING_AUDIO_CONFIG_NAME
    if not pending_path.is_file() or _is_reparse(pending_path):
        return None
    try:
        raw = pending_path.read_bytes()
    except OSError:
        return None
    sha256 = hashlib.sha256(raw).hexdigest()
    valid = True
    error = ''
    preview: dict[str, dict[str, Any]] = {}
    if len(raw) > MAX_AUDIO_CONFIG_BYTES:
        valid = False
        error = '待确认配置超过 64 KiB 上限'
    else:
        try:
            parsed = json.loads(raw.decode('utf-8-sig'))
            if not isinstance(parsed, dict):
                raise ValueError('顶层必须是 JSON 对象')
            for lang, spec in parsed.items():
                if isinstance(spec, dict):
                    cmd = spec.get('command')
                    preview[str(lang)] = {
                        'command': [str(part) for part in cmd] if isinstance(cmd, list) else cmd,
                        'timeout': spec.get('timeout'),
                    }
                else:
                    preview[str(lang)] = {'command': spec, 'timeout': None}
        except (UnicodeDecodeError, ValueError) as exc:
            valid = False
            error = f'格式无效：{exc}'
    return {
        'present': True,
        'valid': valid,
        'sha256': sha256,
        'preview': preview,
        'error': error,
    }


def confirm_pending_audio_config(
    target_data_dir: Path,
    live_config_path: Path,
    *,
    expected_sha256: str,
    activate: bool,
) -> dict[str, Any]:
    pending_path = Path(target_data_dir) / PENDING_AUDIO_CONFIG_NAME
    if not pending_path.is_file() or _is_reparse(pending_path):
        raise ValueError('未找到待确认的旧版 audio.json 配置')
    if not activate:
        pending_path.unlink(missing_ok=True)
        return {'activated': False, 'discarded': True}
    raw = pending_path.read_bytes()
    actual_sha = hashlib.sha256(raw).hexdigest()
    if not expected_sha256 or actual_sha.lower() != expected_sha256.strip().lower():
        raise ValueError('待确认配置校验摘要不匹配，已拒绝启用')
    if len(raw) > MAX_AUDIO_CONFIG_BYTES:
        raise ValueError('待确认配置超过 64 KiB 上限')
    try:
        parsed = json.loads(raw.decode('utf-8-sig'))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f'待确认配置 JSON 无效：{exc}') from exc
    if not isinstance(parsed, dict):
        raise ValueError('待确认配置顶层必须是 JSON 对象')
    live = Path(live_config_path)
    live.parent.mkdir(parents=True, exist_ok=True)
    partial = live.with_name(f'.{live.name}.partial-{os.getpid()}')
    try:
        partial.write_bytes(raw)
        partial.replace(live)
    finally:
        partial.unlink(missing_ok=True)
    pending_path.unlink(missing_ok=True)
    return {'activated': True, 'discarded': False}
