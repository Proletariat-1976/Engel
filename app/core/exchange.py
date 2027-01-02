"""Portable vocabulary only. No database access, file extraction or audio downloads.

V1: a UTF-8 JSON manifest and UTF-8 JSON Lines, one complete sense per line.
Hashes detect accidental changes, not the identity or trustworthiness of an author.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
import zlib

from app.core.models import AppSettings, CardRecord, EntryItem
from app.core import holdouts, usages

MAX_BOOK_BYTES = 16 * 1024 * 1024
MAX_ENTRIES = 100_000
_MAX_MANIFEST = 8 * 1024 * 1024  # V1 plus a full course's optional cluster payload
_MAX_CONTENT = 64 * 1024 * 1024
_MAX_LINE = 512 * 1024
_MEMBERS = {'manifest.json': _MAX_MANIFEST, 'entries.jsonl': _MAX_CONTENT}
_HEADERS = {
    'title': '词书', 'lang': '语种', 'book_uid': '词书标识', 'domain': '领域',
    'level': '等级', 'author': '作者', 'version': '词书版本', 'source': '来源', 'course_schema': '课程格式',
    'license_text': '授权',
    'study_mode': '学习模式',
    'min_app_version': '最低程序版本',
}
_SENSE = (
    'lang', 'entry_type', 'headword', 'lemma_uid', 'sense_uid', 'sense_key', 'pos',
    'cefr_level', 'frequency_rank', 'ipa', 'gloss_zh', 'gloss_l2', 'etymology_note',
    'cognates', 'morphology', 'domain', 'sense_synonyms', 'confusables', 'extra_fields',
    'provenance', 'contexts',
)
_CONTEXT = (
    'sentence', 'target_form', 'blank_answers', 'inflection_tier', 'tense_hint',
    'translation_zh', 'translation_en', 'collocation_hint', 'valid_synonyms', 'synonym_notes', 'difficulty', 'usage_id',
    'subgroup_id',
)
_SOURCE = ('kind', 'name', 'source', 'lang', 'version', 'license_text', 'source_id', 'author', 'book_uid')

# Imported extension keys and language-plugin fields are open-ended. Do not use
# them as a back door for app-owned data, even inside nested extension objects.
_APP_FIELDS = AppSettings.model_fields.keys() | CardRecord.model_fields.keys()
_PRIVATE = re.compile(
    r'^(?:_|user|personal|private|password|secret|token|api_?key|ai_|proxy|settings|profile|email|phone|'
    r'card|fsrs|review|study|progress|history|session|schedule|lifecycle|due_|encoded_|'
    r'buried_|unlocked_|last_|created_at|updated_at|audio_|entry_id|entry_source|root_entry_id|'
    r'reps$|stage$|lapses$|id$|用户|个人|学习|复习|进度|密钥|设置)', re.I,
)


def _extension(value, depth=0):
    if depth > 12:
        raise ValueError('词书扩展字段嵌套过深')
    if isinstance(value, dict):
        return {k: _extension(v, depth + 1) for k, v in value.items()
                if isinstance(k, str) and k.strip().lower() not in _APP_FIELDS and not _PRIVATE.match(k.strip())}
    if isinstance(value, list):
        return [_extension(v, depth + 1) for v in value]
    if value is not None and type(value) not in (str, bool, int, float):
        raise ValueError('扩展字段应为 JSON 数据')
    return value


def _pick(obj: dict, fields) -> dict:
    if not isinstance(obj, dict):
        raise ValueError('词书数据应为对象')
    return {key: obj[key] for key in fields if key in obj}


def _uid(value) -> str:
    if (not isinstance(value, str) or not value or len(value) > 256 or value != value.strip()
            or value.splitlines() != [value] or '\x00' in value):
        raise ValueError('缺少或无效的词书/义项标识')
    return value


def _metadata(raw: dict) -> dict:
    meta = _pick(raw, _HEADERS)
    _uid(meta.get('book_uid'))
    if not all(isinstance(v, str) for v in meta.values()):
        raise ValueError('词书头字段必须是文本')
    if not meta.get('title', '').strip() or not meta.get('lang', '').strip():
        raise ValueError('缺少书名或语种')
    if 'study_mode' in meta:
        study_mode(meta['study_mode'])
    return meta


def study_mode(value):
    if value not in ('recall', 'recognition'):
        raise ValueError('无效的词书学习模式')
    return value


def validate_recognition(item, *, require_gloss=True):
    if 'holdout' in item:
        raise ValueError('认读词书不能包含留出题')
    if require_gloss and not (item.get('gloss_zh') or '').strip():
        raise ValueError('认读词条缺少中文释义')
    contexts = item.get('contexts', [])
    if not isinstance(contexts, list) or len(contexts) > 2:
        raise ValueError('认读词条须有 0–2 条完整例句')
    seen = set()
    for ctx in contexts:
        if not isinstance(ctx, dict):
            raise ValueError('认读例句须为对象')
        sentence, zh = ctx.get('sentence'), ctx.get('translation_zh')
        if (not isinstance(sentence, str) or not sentence.strip() or '___' in sentence
                or not isinstance(zh, str) or not zh.strip() or ctx.get('blank_answers')
                or 'valid_synonyms' in ctx or 'synonym_notes' in ctx):
            raise ValueError('认读例句须为带中译的完整句，不得包含挖空或替换字段')
        key = ' '.join(sentence.casefold().split())
        if key in seen:
            raise ValueError('认读词条包含重复例句')
        seen.add(key)


def _example(raw: dict) -> dict:
    ctx = _pick(raw, _CONTEXT)
    if ctx.get('usage_id') == '':
        del ctx['usage_id']  # Keep the original V1 representation when unbound.
    if ctx.get('subgroup_id') == '':
        del ctx['subgroup_id']
    if ctx.get('translation_en') == '':
        del ctx['translation_en']
    return ctx


def _sense(raw: dict, lang: str, seen: set[str]) -> dict:
    item = _pick(raw, _SENSE)
    key = _uid(item.get('sense_uid'))
    if key in seen:
        raise ValueError('词书包含重复义项标识')
    seen.add(key)
    if item.get('lang') != lang:
        raise ValueError('词条语种与词书不符')
    if 'provenance' in item:
        source = _pick(item['provenance'], _SOURCE)
        if any(v is not None and type(v) not in (str, int) for v in source.values()):
            raise ValueError('词条来源字段无效')
        item['provenance'] = source
    for field in ('morphology', 'extra_fields'):
        if field in item:
            item[field] = _extension(item[field])
    # These closed schemas have lexical keys (e.g. 'practice', 'card') or usage IDs.
    # Keep the generic extension privacy filter intact everywhere else.
    extra = raw.get('extra_fields')
    if isinstance(extra, dict):
        for field in ('usages', 'spelling_variants', 'usage_spellings', 'false_friends'):
            if field in extra:
                item['extra_fields'][field] = extra[field]  # validated below
    if not isinstance(item.get('contexts', []), list):
        raise ValueError('例句必须是数组')
    if 'contexts' in item:
        item['contexts'] = [_example(ctx) for ctx in item['contexts']]
    if 'holdout' in raw:
        item['holdout'] = _example(raw['holdout'])
        holdouts.validate(item['holdout'])
    # Validate against the app's vocabulary models without accepting, generating
    # or exporting local primary keys. An unglossed word is a valid catalog item.
    item.setdefault('gloss_zh', '')
    contexts = [dict(ctx, id='', entry_id='') for ctx in item.get('contexts', [])]
    try:
        checked = EntryItem.model_validate(dict(item, id='', contexts=contexts), strict=True)
    except ValueError as exc:
        raise ValueError('词条或例句字段格式错误') from exc
    if not checked.headword.strip() or any(not ctx.sentence.strip() for ctx in checked.contexts):
        raise ValueError('词目或例句正文不能为空')
    if any(not 0 <= ctx.inflection_tier <= 2 or not 1 <= ctx.difficulty <= 5 for ctx in checked.contexts):
        raise ValueError('例句形态层级或难度无效')
    if checked.frequency_rank is not None and not 0 <= checked.frequency_rank < 2**63:
        raise ValueError('词频排名无效')
    usages.validate(item)
    return item


def _json(value) -> bytes:
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                          separators=(',', ':')).encode('utf-8')
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError('无效的词书 JSON 数据') from exc


def _unique_keys(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('重复的 JSON 字段')
    return obj


def _read_json(data: bytes) -> dict:
    try:
        obj = json.loads(data.decode('utf-8'), object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError) as exc:
        raise ValueError('词书 JSON 格式或 UTF-8 编码有误') from exc
    if not isinstance(obj, dict):
        raise ValueError('词书 JSON 应为对象')
    # Reject nonfinite numbers and escaped unpaired surrogates accepted by loads().
    _json(obj)
    return obj


def _portable_clusters(clusters, lang):
    """An explicit lexical schema. 'profile' is teaching text, not learner data."""
    from app.core.relation_store import validate_network
    result = validate_network({'clusters':clusters})['clusters']
    output = []
    for group in result:
        if group['lang'] != lang:
            raise ValueError('关系组语种与词书不符')
        item = _pick(group, ('cluster_id','source_book_uid','version','lang','kind','title','family_id',
                             'condition','condition_rules','context_required','allow_bare','explicit_only'))
        if 'condition_rules' in item:
            item['condition_rules'] = _extension(item['condition_rules'])
        item['relations'] = [_pick(edge,('type','from','to','context_required','allow_bare',
                                        'condition_rules','profile_from','profile_to')) for edge in group['relations']]
        for edge in item['relations']:
            if 'condition_rules' in edge:
                edge['condition_rules'] = _extension(edge['condition_rules'])
        item['members'] = []
        for member in group['members']:
            m = _pick(member, ('anchor','headword','pos','ipa','profile','cue_tag','cefr_level','morphology'))
            if 'morphology' in m:
                m['morphology'] = _extension(m['morphology'])
            m['member_ref'] = _pick(member['member_ref'],('sense_uid','usage_id','lang','headword','pos','external_gloss'))
            item['members'].append(m)
        output.append(item)
    return output


def encode_book(metadata: dict, entries: list[dict], clusters: list[dict] | None = None,
                roots: dict | None = None) -> bytes:
    meta = _metadata(metadata)
    recognition = meta.get('study_mode') == 'recognition'
    if recognition and clusters is not None:
        raise ValueError('认读词书不能包含关系网')
    if len(entries) > MAX_ENTRIES:
        raise ValueError('词条数量超限')
    content = io.BytesIO()
    seen = set()
    for raw in entries:
        if recognition:
            validate_recognition(raw)
        line = _json(_sense(raw, meta['lang'], seen)) + b'\n'
        if len(line) > _MAX_LINE or content.tell() + len(line) > _MAX_CONTENT:
            raise ValueError('单条词目或词书内容过大')
        content.write(line)
    holdouts.check_separation(entries)
    body = content.getvalue()
    manifest_obj = {
        'format': 'vbook', 'format_version': 1, 'metadata': meta, 'entry_count': len(entries),
        'metadata_sha256': hashlib.sha256(_json(meta)).hexdigest(),
        'entries_sha256': hashlib.sha256(body).hexdigest(),
    }
    if clusters is not None:
        manifest_obj['clusters'] = _portable_clusters(clusters,meta['lang'])
        manifest_obj['clusters_sha256'] = hashlib.sha256(_json(manifest_obj['clusters'])).hexdigest()
    if roots is not None:
        from app.core.root_store import validate_package
        roots = validate_package(roots, meta['lang'])
        manifest_obj['roots'] = roots
        manifest_obj['roots_sha256'] = hashlib.sha256(_json(roots)).hexdigest()
    manifest = _json(manifest_obj)
    if len(manifest) > _MAX_MANIFEST:
        raise ValueError('词书头过大')
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('manifest.json', manifest)
        archive.writestr('entries.jsonl', body)
    if output.tell() > MAX_BOOK_BYTES:
        raise ValueError('词书压缩包过大')
    return output.getvalue()


def _decode(archive: zipfile.ZipFile) -> tuple[dict, list[dict], list[dict], dict | None]:
    members = archive.infolist()
    if len(members) != len(_MEMBERS) or {m.orig_filename for m in members} != _MEMBERS.keys():
        raise ValueError('词书包缺少必要文件，或包含重复、额外文件')
    for member in members:
        if member.file_size > _MEMBERS[member.filename]:
            raise ValueError('词书解压大小超限')
        if member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) or member.flag_bits & 1:
            raise ValueError('词书包不支持加密或此压缩方式')
    manifest = _read_json(archive.read('manifest.json'))
    version = manifest.get('format_version')
    if manifest.get('format') != 'vbook' or type(version) is not int or version != 1:
        raise ValueError('不支持的词书格式或版本，当前支持 vbook 1')
    count = manifest.get('entry_count')
    if type(count) is not int or not 0 <= count <= MAX_ENTRIES:
        raise ValueError('词条数量无效或超限')
    meta = _metadata(manifest.get('metadata'))
    recognition = meta.get('study_mode') == 'recognition'
    if recognition and ('clusters' in manifest or 'clusters_sha256' in manifest):
        raise ValueError('认读词书不能包含关系网')
    if 'clusters' in manifest or 'clusters_sha256' in manifest:
        if hashlib.sha256(_json(manifest.get('clusters'))).hexdigest() != manifest.get('clusters_sha256'):
            raise ValueError('词书关系网校验失败')
    roots = manifest.get('roots')
    if 'roots' in manifest or 'roots_sha256' in manifest:
        if roots is None or hashlib.sha256(_json(roots)).hexdigest() != manifest.get('roots_sha256'):
            raise ValueError('词根包校验失败')
        from app.core.root_store import validate_package
        roots = validate_package(roots, meta['lang'])
    try:
        clusters = _portable_clusters(manifest.get('clusters', []),meta['lang'])
    except (TypeError, ValueError) as exc:
        raise ValueError('词书关系网字段格式错误') from exc
    if hashlib.sha256(_json(meta)).hexdigest() != manifest.get('metadata_sha256'):
        raise ValueError('词书头校验失败')
    entries, seen = [], set()
    digest = hashlib.sha256()
    with archive.open('entries.jsonl') as stream:
        while line := stream.readline(_MAX_LINE + 1):
            if len(line) > _MAX_LINE or len(entries) >= count:
                raise ValueError('词条大小或数量超限')
            digest.update(line)
            raw = _read_json(line)
            if recognition:
                validate_recognition(raw)
            entries.append(_sense(raw, meta['lang'], seen))
    if len(entries) != count or digest.hexdigest() != manifest.get('entries_sha256'):
        raise ValueError('词书条数或内容校验失败')
    holdouts.check_separation(entries)
    return meta, entries, clusters, roots


def decode_book(data: bytes) -> tuple[dict, list[dict]]:
    meta, entries, _ = decode_book_full(data)
    return meta, entries


def decode_book_full(data: bytes) -> tuple[dict, list[dict], list[dict]]:
    """Decode vbook plus its optional relation network; legacy V1 stays valid."""
    return decode_book_package(data)[:3]


def decode_book_package(data: bytes) -> tuple[dict, list[dict], list[dict], dict | None]:
    """Decode V1 plus the optional independent root package."""
    if not isinstance(data, bytes) or len(data) > MAX_BOOK_BYTES:
        raise ValueError('词书包无效或过大')
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return _decode(archive)
    except (zipfile.BadZipFile, EOFError, OSError, RuntimeError, zlib.error) as exc:
        raise ValueError('词书包已损坏或不是有效的 ZIP 文件') from exc


def _one_line(text: str) -> str:
    return ' '.join(text.replace('\t', ' ').splitlines()).strip()


def encode_txt(metadata: dict, entries: list[dict]) -> str:
    """Readable outline, not a lossless backup: use .vbook for rich fields."""
    meta = _metadata(metadata)
    lines = ['# 格式版本: 1']
    lines.extend(f'# {label}: {_one_line(meta[key])}' for key, label in _HEADERS.items() if meta.get(key))
    lines.append('')
    seen = set()
    for raw in entries:
        item = _sense(raw, meta['lang'], seen)
        word, gloss = (_one_line(item[k]).replace('|', '∣').replace('｜', '∣') for k in ('headword', 'gloss_zh'))
        lines.append(f"# 义项标识: {item['sense_uid']}")
        lines.append(f'{word} | {gloss}' if gloss else word)
    return '\n'.join(lines) + '\n'
