"""Manifest-driven official wordbook catalog (wordbooks/catalog.json)."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app import paths
from app.core.exchange import MAX_BOOK_BYTES, decode_book_package

CATALOG_FILENAME = 'catalog.json'
CATALOG_SCHEMA_VERSION = 1
_SEMVER_RE = re.compile(r'^[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}$')


def parse_semver(version: str | None) -> tuple[int, ...] | None:
    if not isinstance(version, str) or not _SEMVER_RE.fullmatch(version.strip()):
        return None
    return tuple(int(part) for part in version.strip().split('.'))


def check_min_app_version(min_app_version: str | None) -> None:
    """Raise ValueError when a wordbook requires a newer Engel version than running."""
    if not min_app_version or not isinstance(min_app_version, str) or not min_app_version.strip():
        return
    from app import __version__

    min_v = parse_semver(min_app_version)
    app_v = parse_semver(__version__)
    if min_v is None:
        return
    if app_v is None:
        return
    if min_v > app_v:
        raise ValueError(f'此词书需要 Engel {min_app_version.strip()} 或更高版本（当前版本 {__version__}），请先升级程序')


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _valid_filename(name: Any) -> bool:
    return (
        isinstance(name, str)
        and bool(name.strip())
        and name == name.strip()
        and Path(name).name == name
        and '/' not in name
        and '\\' not in name
        and '..' not in name
        and name.lower().endswith('.vbook')
    )


def generate_catalog(
    wordbooks_dir: Path,
    *,
    min_app_version: str = '1.2.0',
    write: bool = True,
) -> dict[str, Any]:
    """Scan top-level .vbook files and build a verified catalog.json manifest."""
    root = Path(wordbooks_dir).resolve()
    if not root.is_dir():
        raise ValueError(f'词书目录不存在：{root}')
    books: list[dict[str, Any]] = []
    seen_uids: set[str] = set()
    for path in sorted(root.glob('*.vbook'), key=lambda p: p.name.casefold()):
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError(f'词书路径无效或包含链接：{path.name}')
        data = path.read_bytes()
        if len(data) > MAX_BOOK_BYTES:
            raise ValueError(f'词书文件超过大小限制：{path.name}')
        meta, entries, _clusters, _roots = decode_book_package(data)
        uid = meta['book_uid']
        if uid in seen_uids:
            raise ValueError(f'存在重复的词书标识 book_uid：{uid}')
        seen_uids.add(uid)
        books.append({
            'book_uid': uid,
            'file': path.name,
            'title': meta['title'],
            'lang': meta['lang'],
            'level': meta.get('level', ''),
            'version': meta.get('version', '1.0.0'),
            'study_mode': meta.get('study_mode', 'recall'),
            'entry_count': len(entries),
            'min_app_version': min_app_version,
            'sha256': _sha256_bytes(data),
            'license_text': meta.get('license_text', ''),
            'source': meta.get('source', ''),
        })
    books.sort(key=lambda item: (item['lang'], item['level'], item['book_uid']))
    payload = {
        'schema_version': CATALOG_SCHEMA_VERSION,
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'books': books,
    }
    if write:
        target = root / CATALOG_FILENAME
        tmp = target.with_suffix('.json.partial')
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
        tmp.replace(target)
    return payload


def load_catalog(wordbooks_dir: Path | None = None) -> dict[str, Any]:
    """Load and validate wordbooks/catalog.json without raising on absent files."""
    root = Path(wordbooks_dir) if wordbooks_dir is not None else paths.WORDBOOKS_DIR
    manifest_path = root / CATALOG_FILENAME
    if not manifest_path.is_file():
        return {'schema_version': CATALOG_SCHEMA_VERSION, 'books': [], 'present': False, 'errors': []}
    errors: list[str] = []
    try:
        if manifest_path.is_symlink() or not manifest_path.resolve().is_relative_to(root.resolve()):
            raise ValueError('catalog.json 不能是符号链接')
        raw = json.loads(manifest_path.read_text(encoding='utf-8-sig'))
        if not isinstance(raw, dict) or raw.get('schema_version') != CATALOG_SCHEMA_VERSION:
            raise ValueError('catalog.json 格式或版本不受支持')
        items = raw.get('books')
        if not isinstance(items, list):
            raise ValueError('catalog.json 的 books 必须是数组')
    except (OSError, ValueError) as exc:
        return {'schema_version': CATALOG_SCHEMA_VERSION, 'books': [], 'present': True, 'errors': [str(exc)]}

    books: list[dict[str, Any]] = []
    seen_uids: set[str] = set()
    for idx, entry in enumerate(items, start=1):
        if not isinstance(entry, dict):
            errors.append(f'第 {idx} 项不是对象')
            continue
        uid = entry.get('book_uid')
        filename = entry.get('file')
        lang = entry.get('lang')
        digest = entry.get('sha256')
        if not isinstance(uid, str) or not uid.strip() or uid != uid.strip():
            errors.append(f'第 {idx} 项缺少有效 book_uid')
            continue
        if uid in seen_uids:
            errors.append(f'第 {idx} 项 book_uid 重复：{uid}')
            continue
        if not _valid_filename(filename):
            errors.append(f'第 {idx} 项文件名非法：{filename}')
            continue
        if not isinstance(lang, str) or not lang.strip():
            errors.append(f'第 {idx} 项缺少 lang')
            continue
        if not isinstance(digest, str) or not re.fullmatch(r'[0-9a-fA-F]{64}', digest):
            errors.append(f'第 {idx} 项缺少有效 sha256')
            continue
        seen_uids.add(uid)
        books.append({
            'book_uid': uid,
            'file': filename,
            'title': str(entry.get('title') or uid),
            'lang': lang,
            'level': str(entry.get('level') or ''),
            'version': str(entry.get('version') or ''),
            'study_mode': str(entry.get('study_mode') or 'recall'),
            'entry_count': int(entry.get('entry_count') or 0),
            'min_app_version': str(entry.get('min_app_version') or ''),
            'sha256': digest.lower(),
            'license_text': str(entry.get('license_text') or ''),
            'source': str(entry.get('source') or ''),
        })
    return {
        'schema_version': CATALOG_SCHEMA_VERSION,
        'generated_at': str(raw.get('generated_at') or ''),
        'books': books,
        'present': True,
        'errors': errors,
    }


def catalog_by_uid(wordbooks_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    return {item['book_uid']: item for item in load_catalog(wordbooks_dir)['books']}


def is_official_uid(uid: str | None, wordbooks_dir: Path | None = None) -> bool:
    """Return True when uid appears in catalog.json, or fallback conservatively when absent."""
    if not isinstance(uid, str) or not uid.strip():
        return False
    loaded = load_catalog(wordbooks_dir)
    if loaded['present'] and loaded['books']:
        return uid in {item['book_uid'] for item in loaded['books']}
    return uid.startswith('lr:')


def load_verified_package(uid: str, wordbooks_dir: Path | None = None) -> tuple[dict[str, Any], bytes]:
    """Load an official .vbook listed in catalog.json and verify SHA-256 and metadata."""
    root = (Path(wordbooks_dir) if wordbooks_dir is not None else paths.WORDBOOKS_DIR).resolve()
    item = catalog_by_uid(root).get(uid)
    if item is None:
        raise ValueError(f'官方词书清单中未找到：{uid}')
    check_min_app_version(item.get('min_app_version'))
    path = root / item['file']
    if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root):
        raise ValueError(f'官方词书文件缺失或路径异常：{item["file"]}')
    data = path.read_bytes()
    if len(data) > MAX_BOOK_BYTES:
        raise ValueError(f'官方词书超过大小限制：{item["file"]}')
    if _sha256_bytes(data) != item['sha256']:
        raise ValueError(f'官方词书 SHA-256 校验失败：{item["file"]}')
    meta, _entries, _clusters, _roots = decode_book_package(data)
    check_min_app_version(meta.get('min_app_version'))
    if (
        meta['book_uid'] != item['book_uid']
        or meta['lang'] != item['lang']
        or meta.get('version', '') != item['version']
    ):
        raise ValueError(f'官方词书元数据与清单不符：{item["file"]}')
    return item, data


def _installed_version(conn, book_id: str, uid: str) -> str:
    row = conn.execute(
        '''SELECT json_extract(payload,'$.metadata.version') FROM import_batches
           WHERE json_extract(payload,'$.book_id')=? AND json_extract(payload,'$.metadata.book_uid')=?
           ORDER BY rowid DESC LIMIT 1''',
        (book_id, uid),
    ).fetchone()
    if row and row[0]:
        return str(row[0])
    meta_row = conn.execute('SELECT payload FROM book_meta WHERE book_id=?', (book_id,)).fetchone()
    if meta_row and meta_row[0]:
        version = json.loads(meta_row[0]).get('version')
        if version:
            return str(version)
    return ''


def source_uids(conn, book_id):
    rows = conn.execute('''SELECT json_extract(payload,'$.metadata.book_uid') FROM import_batches
                           WHERE json_extract(payload,'$.book_id')=?
                           UNION SELECT json_extract(payload,'$.course_source_uid') FROM book_meta WHERE book_id=?''',
                        (book_id, book_id))
    return {uid.strip() for (uid,) in rows if isinstance(uid, str) and uid.strip()}


def _find_installed_book(conn, lang: str, uid: str):
    row = conn.execute(
        "SELECT * FROM books WHERE lang=? AND portable_uid=? AND uninstalled=0 AND kind!='personal'",
        (lang, uid),
    ).fetchone()
    if row:
        return row
    candidates = conn.execute(
        '''SELECT DISTINCT b.* FROM books b
           LEFT JOIN book_meta m ON m.book_id=b.id
           LEFT JOIN import_batches i ON json_extract(i.payload,'$.book_id')=b.id
           WHERE b.lang=? AND b.uninstalled=0 AND b.kind='custom'
             AND (json_extract(m.payload,'$.course_source_uid')=?
                  OR json_extract(i.payload,'$.metadata.book_uid')=?)
           ORDER BY b.rowid''',
        (lang, uid, uid),
    ).fetchall()
    candidates = [b for b in candidates if source_uids(conn, b['id']) == {uid}]
    return candidates[0] if len(candidates) == 1 else None


def detect_legacy_mixed_books(db) -> list[dict[str, Any]]:
    """Warn about imported personal books and multi-source custom books."""
    mixed: list[dict[str, Any]] = []
    with db._connect_user() as conn:
        books = conn.execute(
            "SELECT id, title, lang, enabled, kind FROM books WHERE uninstalled=0 ORDER BY rowid"
        ).fetchall()
        for row in books:
            sources = sorted(source_uids(conn, row['id']))
            if len(sources) > 1 or (sources and row['kind'] == 'personal'):
                mixed.append({
                    'book_id': row['id'],
                    'title': row['title'],
                    'lang': row['lang'],
                    'enabled': bool(row['enabled']),
                    'source_uids': sources,
                })
    return mixed


def inspect_official_status(db, wordbooks_dir: Path | None = None) -> dict[str, Any]:
    """Compare catalog.json entries against currently installed books in the profile."""
    root = (Path(wordbooks_dir) if wordbooks_dir is not None else paths.WORDBOOKS_DIR).resolve()
    manifest = load_catalog(root)
    results: list[dict[str, Any]] = []
    with db._connect_user() as conn:
        for item in manifest['books']:
            uid = item['book_uid']
            file_path = root / item['file']
            file_ok = file_path.is_file() and not file_path.is_symlink() and file_path.resolve().is_relative_to(root)
            error = '' if file_ok else '词书文件缺失'
            row = _find_installed_book(conn, item['lang'], uid)
            installed_version = _installed_version(conn, row['id'], uid) if row else ''
            if not file_ok:
                status = 'file_invalid'
            elif row is None:
                status = 'not_installed'
            else:
                incoming_v = parse_semver(item['version'])
                current_v = parse_semver(installed_version)
                if incoming_v and current_v:
                    if incoming_v > current_v:
                        status = 'upgrade_available'
                    elif incoming_v < current_v:
                        status = 'installed_newer'
                    else:
                        status = 'up_to_date'
                elif installed_version and installed_version != item['version']:
                    status = 'upgrade_available'
                else:
                    status = 'up_to_date'
            results.append({
                'book_uid': uid,
                'title': item['title'],
                'lang': item['lang'],
                'level': item['level'],
                'version': item['version'],
                'study_mode': item['study_mode'],
                'entry_count': item['entry_count'],
                'min_app_version': item['min_app_version'],
                'license_text': item['license_text'],
                'status': status,
                'installed_book_id': row['id'] if row else None,
                'installed_title': row['title'] if row else None,
                'installed_version': installed_version,
                'enabled': bool(row['enabled']) if row else False,
                'file_ok': file_ok,
                'error': error,
            })
    return {
        'present': manifest['present'],
        'errors': manifest['errors'],
        'wordbooks_dir': str(root),
        'books': results,
        'legacy_mixed_books': detect_legacy_mixed_books(db),
    }
