"""HTTP boundary for local vocabulary imports, sharing and extension dictionaries."""
from __future__ import annotations

import base64
import binascii
import json
import logging
import re
import sqlite3
from contextlib import contextmanager, nullcontext

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from app.core.catalog import entry_gloss
from app.core.exchange import MAX_BOOK_BYTES, decode_book_package, encode_book, encode_txt
from app.core.importer import build_ai_batch_prompt
from app.plugins.registry import registry

logger = logging.getLogger(__name__)
_MAX_DICTIONARY_BYTES = 256 * 1024 * 1024


class ImportPreviewReq(BaseModel):
    raw_text: str = ''
    default_lang: str = 'de'
    book_id: str | None = None
    domain: str = ''
    level: str = ''
    vbook: str | None = None
    revise_fields: bool = False
    prefer_package_target: bool = False


class ImportCommitReq(ImportPreviewReq):
    selections: dict[str, list[str]] | None = None
    fingerprint: str = ''
    skip_duplicates: bool = True
    skip_stage0: bool = False


class DictionaryReq(BaseModel):
    name: str
    lang: str
    version: str
    license_text: str
    raw_text: str


def _language(code: str):
    if not registry.has(code):
        raise HTTPException(400, f'未安装该语种插件：{code}')


def _limit_text(text: str, limit: int):
    # Do not allocate another whole UTF-8 dictionary just to check its size.
    if len(text) <= limit and sum(len(text[i:i + 65536].encode('utf-8'))
                                  for i in range(0, len(text), 65536)) <= limit:
        return
    raise HTTPException(413, f'文件超过 {limit // (1024 * 1024)} MiB 限制')


@contextmanager
def _errors(*, writing=False):
    # Catalog/Extensions own their transactions. Translate errors only after
    # their context managers have unwound, never swallow errors mid-transaction.
    prefix = '本次写入已回滚：' if writing else ''
    try:
        yield
    except ValueError as exc:
        raise HTTPException(400, prefix + str(exc)) from exc
    except sqlite3.Error as exc:
        raise HTTPException(400, prefix + '本地数据库操作失败，请检查数据冲突、可用空间或占用情况') from exc


def _input(req: ImportPreviewReq) -> dict:
    _language(req.default_lang)
    decoded = None
    if req.vbook:
        if req.raw_text.strip():
            raise ValueError('请选择词书包或文本中的一种，不可同时导入')
        if len(req.vbook) > 4 * ((MAX_BOOK_BYTES + 2) // 3):
            raise HTTPException(413, '词书包过大')
        try:
            data = base64.b64decode(req.vbook, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ValueError('词书包 Base64 编码无效') from exc
        if len(data) > MAX_BOOK_BYTES:
            raise HTTPException(413, '词书包过大')
        decoded = decode_book_package(data)
        if not decoded[2] and decoded[3] is None:
            decoded = decoded[:2]
        if decoded[0]['lang'] != req.default_lang:
            raise ValueError('词书语种与当前语种不符，请切换后再导入')
    else:
        _limit_text(req.raw_text, MAX_BOOK_BYTES)
    book_id = req.book_id
    if req.prefer_package_target and decoded and decoded[0].get('study_mode') == 'recognition':
        book_id = None
    return dict(raw_text=req.raw_text, default_lang=req.default_lang, book_id=book_id,
                domain=req.domain, level=req.level, decoded=decoded,
                **({'prefer_package_target': True} if req.prefer_package_target else {}),
                **({'revise_fields': True} if req.revise_fields else {}))


def _filename(title: str, extension: str) -> str:
    # Titles are editable/imported. Never turn one into a client-side path.
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '_', title)[:60].strip(' .') or '词书'
    if re.match(r'^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)', name, re.I):
        name = '_' + name
    return f'{name}.{extension}'


def _completion_prompt(meta: dict, entries: list[dict]) -> dict:
    lines = []
    mode = meta.get('study_mode', 'recall')
    for entry in entries:
        gloss = entry_gloss(entry, mode)
        examples = entry.get('contexts') or []
        if gloss and (mode == 'recognition' or any((c.get('sentence') or '').strip(' _\r\n\t') for c in examples)):
            continue
        # Only the fields needed to disambiguate a sense leave the local editor
        # when the user elects to copy this prompt. No book, author or history.
        row = {k: entry.get(k) or '' for k in ('lang', 'headword', 'sense_uid', 'pos', 'gloss_zh')}
        extra = entry.get('extra_fields') or {}
        if mode == 'recall' and extra.get('bridge_lang') == 'en':
            row['extra_fields'] = {'bridge_lang': 'en', 'gloss_en': extra.get('gloss_en', '')}
            if extra.get('gloss_policy') == 'bridge_only':
                row['extra_fields']['gloss_policy'] = 'bridge_only'
                row['cefr_level'] = entry.get('cefr_level') or ''
        lines.append(json.dumps(row))
    prompt = build_ai_batch_prompt(meta['lang'], '\n'.join(lines), completion=True) if lines else ''
    return {'prompt': prompt, 'count': len(lines)}


def register_catalog(app: FastAPI, database) -> None:
    from app.core import catalog

    @app.post('/api/import/preview')
    def import_preview(req: ImportPreviewReq):
        with _errors():
            return catalog.preview(database, **_input(req))

    @app.post('/api/import/commit')
    def import_commit(req: ImportCommitReq):
        with _errors(writing=True):
            result = catalog.commit(database, **_input(req), selections=req.selections,
                                    fingerprint=req.fingerprint, skip_duplicates=req.skip_duplicates,
                                    skip_stage0=req.skip_stage0)
        result.pop('_words', None)
        result['audio_queued'] = 0
        return result

    @app.get('/api/books/{book_id}/export')
    def export_book(book_id: str, format: str = 'vbook'):
        if format not in ('txt', 'vbook'):
            raise HTTPException(400, '导出格式应为 txt 或 vbook')
        with _errors(), getattr(database,'_write_lock',nullcontext()):
            meta, entries = catalog.export_data(database, book_id)
            _language(meta['lang'])
            if format == 'vbook':
                store = getattr(database,'relations',None)
                recognition = meta.get('study_mode') == 'recognition'
                groups = store.export_book(book_id,local=True) if store and not recognition else []
                if store and not recognition:
                    meta = {**meta, **store.source_metadata(book_id)}
                roots = getattr(database, 'roots', None)
                if roots is not None:
                    roots = roots.export_package(meta['lang'], entries=entries, book_uid=meta['book_uid'])
                data = encode_book(meta, entries, groups or None, roots=roots)
            else:
                data = encode_txt(meta, entries).encode('utf-8')
                if len(data) > MAX_BOOK_BYTES:
                    raise HTTPException(413, '文本词书过大，请改用 vbook')
            return {'filename': _filename(meta['title'], format), 'data': base64.b64encode(data).decode('ascii')}

    @app.get('/api/books/{book_id}/prompt')
    def completion_prompt(book_id: str):
        with _errors():
            meta, entries = catalog.export_data(database, book_id)
            _language(meta['lang'])
            return _completion_prompt(meta, entries)

    @app.get('/api/dictionaries')
    def dictionaries(lang: str):
        _language(lang)
        with _errors():
            return {'items': catalog.extensions(database).list_packs(lang)}

    @app.post('/api/dictionaries')
    def install_dictionary(req: DictionaryReq):
        _language(req.lang)
        with _errors(writing=True):
            _limit_text(req.raw_text, _MAX_DICTIONARY_BYTES)
            result = catalog.extensions(database).install(req.raw_text, req.lang, req.name,
                                                          req.version, req.license_text)
            return {'count': result['count'], 'skipped': result['skipped']}

    @app.delete('/api/dictionaries')
    def remove_dictionary(lang: str, name: str):
        _language(lang)
        with _errors(writing=True):
            return {'ok': True, 'removed': catalog.extensions(database).remove(lang, name)}
