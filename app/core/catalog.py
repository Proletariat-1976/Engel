"""Resolve dictionary suggestions into permanent local senses. Never schedule a dictionary row."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import uuid

from app.core import holdouts, migrations, usages, relation_sync
from app.core.books import LEVELS
from app.core.exchange import MAX_ENTRIES, _uid, study_mode, validate_recognition
from app.core.extensions import Extensions
from app.core.importer import _finalize_entry_dict, _normalized, _normalized_pos, _sense_match, parse_batch_text
from app.core.models import EntryItem

EXTRA = ('domain', 'sense_synonyms', 'confusables', 'extra_fields', 'provenance')
FIELDS = ('pos', 'cefr_level', 'ipa', 'frequency_rank', 'gloss_zh', 'gloss_l2', 'etymology_note',
          'morphology', 'cognates', *EXTRA)
EXAMPLE = ('translation_zh', 'translation_en', 'collocation_hint', 'tense_hint', 'valid_synonyms', 'synonym_notes')
LEGACY_COURSES = {'viss-en-basic-trial', 'viss-en-basic-pilot100', 'viss-en-basic-full', 'book_basic_de_en_100_pilot'}


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def extensions(db):
    return Extensions(db.seed_db_path.parent / 'extensions.db')


def register_entry(conn, entry, payload):
    entry.lemma_uid, entry.sense_uid = migrations.register(
        conn, entry.entry_source, entry.id, entry.lang, entry.headword,
        payload.get('sense_uid') or '', payload.get('lemma_uid') or '')
    extra = {k: payload[k] for k in EXTRA if payload.get(k)}
    if extra:
        checked = EntryItem.model_validate({**entry.model_dump(), **extra})
        for k in extra:
            setattr(entry, k, getattr(checked, k))
        conn.execute('UPDATE sense_index SET payload=? WHERE sense_uid=?', (_json(extra), entry.sense_uid))


def _fill(base, additions, keys):
    """Conflicts keep the original; relations can acquire missing notes later."""
    changed = {}
    for key in keys:
        value = additions.get(key)
        if value in (None, '', [], {}):
            continue
        old = base.get(key)
        if isinstance(value, dict):
            value = {**value, **(old or {})}
            if key == 'morphology' and isinstance(old, dict):
                saved, incoming = old.get('collocations'), additions[key].get('collocations')
                if isinstance(saved, list) and isinstance(incoming, list) and all(
                        isinstance(text, str) for text in saved + incoming):
                    value['collocations'] = list(dict.fromkeys(saved + incoming))
            for k, v in additions[key].items():
                if value[k] in ('', None):
                    value[k] = v
        elif isinstance(value, list):
            value = list(dict.fromkeys([*(old or []), *value]))
        elif old not in (None, ''):
            continue
        if value != old:
            changed[key] = value
    return changed


def enrich(conn, entry, index=None, notes=None):
    if index is None:
        index = conn.execute('SELECT * FROM sense_index WHERE entry_source=? AND entry_id=?',
                             (entry.entry_source, entry.id)).fetchone()
    if index:
        entry.lemma_uid, entry.sense_uid = index['lemma_uid'], index['sense_uid']
        for k, v in _fill(vars(entry), json.loads(index['payload']), FIELDS).items():
            setattr(entry, k, v)
    if notes is None and entry.contexts:
        notes = {r[0]: json.loads(r[1]) for r in conn.execute(
            'SELECT * FROM context_meta WHERE context_id IN (SELECT value FROM json_each(?))',
            (_json([x.id for x in entry.contexts]),))}
    # Retire the material, not its ID: historical reviews and personal annotations
    # retain their original foreign references, even across a version rollback.
    if notes:
        entry.contexts = [c for c in entry.contexts if not notes.get(c.id, {}).get('_retired')]
    for ctx in entry.contexts:
        if notes and ctx.id in notes:
            ctx.usage_id = notes[ctx.id].get('usage_id', '')
            ctx.subgroup_id = notes[ctx.id].get('subgroup_id', '')
            for k, v in _fill(vars(ctx), notes[ctx.id], EXAMPLE).items():
                setattr(ctx, k, v)
    return entry


def _local(db, conn, lang, words):
    # Read only entries under the requested lemmas. No per-word connections, no FSRS data.
    grouped = defaultdict(list)
    for src, table in [('custom', 'custom_entries'), ('seed', 'lex.entries')]:
        rows = conn.execute(f'''SELECT e.*, s.lemma_uid,s.sense_uid,s.payload,l.normalized,s.rowid AS sense_order
            FROM lemmas l JOIN sense_index s USING(lemma_uid) JOIN {table} e ON e.id=s.entry_id
            WHERE l.lang=? AND l.normalized IN (SELECT value FROM json_each(?)) AND s.entry_source=?''',
            (lang, _json(words), src))
        # Only the order within a lemma matters. Sorting every wide entry and
        # its JSON payload in SQLite can spill a full course to the OS temp dir.
        same_lemma = defaultdict(list)
        for r in rows:
            entry = enrich(conn, db._row_to_entry(r, src, []), r).model_dump(exclude={'contexts'})
            same_lemma[r['normalized']].append((r['sense_order'],entry))
        for lemma, candidates in same_lemma.items():
            grouped[lemma].extend(entry for _,entry in sorted(candidates))
    return grouped


def _rank(item, domain, level):
    lev = (item.get('cefr_level') or '').upper()
    distance = abs(LEVELS.index(lev) - LEVELS.index(level)) if lev in LEVELS[:-1] and level in LEVELS[:-1] else 7
    return (not usages.bridge_gloss(item), bool(domain) and _normalized(item.get('domain') or '') != _normalized(domain),
            distance, item.get('frequency_rank') or 2**63, not item.get('entry_source'), item['sense_uid'])


def _resolve_uid(conn, uid):
    if not uid:
        return None
    if _uid(uid) == 'new':
        raise ValueError('义项标识不能使用保留字 new')
    sql = '''SELECT s.sense_uid,l.lang,l.normalized FROM sense_index s JOIN lemmas l USING(lemma_uid)
             WHERE s.sense_uid=?'''
    row = conn.execute(sql,(uid,)).fetchone()
    if row:
        return row
    alias = conn.execute('SELECT sense_uid FROM sense_aliases WHERE alias=?',(uid,)).fetchone()
    return conn.execute(sql,(alias[0],)).fetchone() if alias else None


def _match(conn, item, local, *, dictionary_suggestion=False):
    uid = item.get('sense_uid')
    existing = _resolve_uid(conn, uid)
    if existing:
        if existing['lang'] != item['lang'] or existing['normalized'] != _normalized(item['headword']):
            raise ValueError(f"义项标识与词目或语种冲突：{item['headword']}")
        found = next((x for x in local if x['sense_uid'] == existing['sense_uid']), None)
        if not found:
            raise ValueError('义项索引与本地词条不一致，请检查数据库')
        return found
    # A book's UID is an identity, not a hint. Only a dictionary suggestion
    # chosen for an unkeyed personal row can acquire a new alias by similarity.
    if uid and (not dictionary_suggestion or not usages.bridge_gloss(item)):
        return None
    match = _sense_match(item, local)
    # Distinct IDs in a single dictionary can represent distinct senses with identical glosses.
    if match and uid and uid.startswith('ext:') and match['sense_uid'].startswith('ext:'):
        if item.get('provenance', {}).get('name') == match.get('provenance', {}).get('name'):
            return None
    if match is None and len(local) == 1 and not usages.bridge_gloss(local[0]):
        return local[0]
    return match


def _identity_conflicts(item, current):
    if item['sense_uid'] != current['sense_uid']:
        return ['旧别名指向另一义项，需核对迁移关系']
    conflicts = []
    for key in ('sense_key', 'entry_type', 'pos', 'gloss_zh', 'gloss_l2'):
        if key in item.get('_inferred', ()):
            continue
        a, b = current.get(key), item.get(key)
        if key == 'pos':
            a, b = _normalized_pos(current), _normalized_pos(item)
        if a and b and a.strip() != b.strip():
            conflicts.append(f'{key}：{a} → {b}')
    return conflicts


def _usage_conflict(item, current):
    # Definitions are shared by all memberships, unlike examples and holdouts.
    # A fill-only merge must never reinterpret an ID or drop a new definition.
    def signature(e):
        extra = e.get('extra_fields', {})
        return (extra.get('bridge_lang', 'zh'), extra.get('gloss_policy'), extra.get('gloss_exempt_reason'),
                extra.get('gloss_en'), extra.get('spelling_variants', {}),
                {u['id']: u for u in extra.get('usages', [])})
    return signature(item) != signature(current)


def _context_hash(ctx):
    content = ctx.model_dump(exclude={'id', 'entry_id', 'entry_source'})
    if not ctx.usage_id:
        content.pop('usage_id')  # Preserve the baselines of pre-binding courses.
    if not ctx.subgroup_id:
        content.pop('subgroup_id', None)
    if not ctx.translation_en:
        content.pop('translation_en')
    return hashlib.sha256(_json(content).encode()).hexdigest()


def _context_key(ctx):
    return (' '.join(ctx.sentence.split()), tuple(ctx.blank_answers))


def _course_examples(db, item):
    """Check the same example identities on first import and every subsequent revision."""
    incoming = {}
    for raw in item.get('contexts', []):
        if raw['sentence'].strip() == '___':
            continue
        ctx = db._normalize_context_item('custom', '', raw, default_id='preview')
        key = _context_key(ctx)
        if key in incoming:
            raise ValueError(f"课程例句重复：{item['sense_uid']}")
        incoming[key] = (_context_hash(ctx), raw)
    return incoming


def _course_plan(db, conn, book, source, match, incoming, conflicts, digest):
    """Three-way comparison. Only the original scoped, unedited copy is ours to replace."""
    src, eid = match['entry_source'], match['id']
    if not incoming:
        return None
    rows = conn.execute('''SELECT x.*, b.book_id, n.payload,
        EXISTS(SELECT 1 FROM synonym_whitelist w WHERE w.context_id=x.id) AS annotated
        FROM custom_contexts x LEFT JOIN book_contexts b ON b.context_id=x.id
        LEFT JOIN context_meta n ON n.context_id=x.id
        WHERE x.entry_source=? AND x.entry_id=? AND coalesce(b.book_id,json_extract(n.payload,'$.owner_book'),?)=?
        ORDER BY coalesce(json_extract(n.payload,'$._retired'),0),x.id''', (src, eid, book, book))
    retire, restore = [], []
    protected = 0
    for row in rows:
        if row['sentence'] == '___':
            continue
        digest.update(_json(dict(row)).encode())
        ctx = db._row_to_context(row, src)
        notes = json.loads(row['payload'] or '{}')
        ctx.usage_id = notes.get('usage_id', '')
        ctx.subgroup_id = notes.get('subgroup_id', '')
        ctx.translation_en = notes.get('translation_en', '')
        key = _context_key(ctx)
        wanted = incoming.get(key)
        current = _context_hash(ctx)
        owned = (not notes.get('_user_edited') and row['book_id'] == book and notes.get('_course') == source and notes.get('_baseline') == current
                 and not row['annotated'] and not any(k in notes for k in EXAMPLE if k != 'translation_en'))
        unchanged = wanted and wanted[0] == current
        if notes.get('_retired'):
            if owned and unchanged:
                restore.append(ctx.id)
                incoming.pop(key)
        elif owned and not unchanged:
            retire.append(ctx.id)
        else:
            if wanted and wanted[1].get('usage_id', '') != ctx.usage_id:
                raise ValueError('受保护例句的 usage_id 与课程冲突，无法改绑')
            if not unchanged:
                protected += 1
            incoming.pop(key, None)
    if protected:
        conflicts.append(f'{protected} 条本地修改或来源不明的例句保留原样')
    # Deleted recall books get a new local id on reinstallation. Reuse only
    # pristine examples of this exact course that lost their original owner.
    rebind = []
    if incoming:
        orphaned = conn.execute('''SELECT x.*,n.payload FROM custom_contexts x
            JOIN context_meta n ON n.context_id=x.id
            WHERE x.entry_source=? AND x.entry_id=? AND json_extract(n.payload,'$._course')=?
            AND json_extract(n.payload,'$.owner_book') IS NOT NULL
            AND NOT EXISTS (SELECT 1 FROM books WHERE id=json_extract(n.payload,'$.owner_book'))
            AND NOT EXISTS (SELECT 1 FROM book_contexts WHERE context_id=x.id)
            AND NOT EXISTS (SELECT 1 FROM synonym_whitelist WHERE context_id=x.id)
            ORDER BY x.id''', (src, eid, source))
        for row in orphaned:
            notes = json.loads(row['payload'])
            if (notes.get('_retired') or notes.get('_user_edited') or
                    any(k in notes for k in EXAMPLE if k != 'translation_en')):
                continue
            ctx = db._row_to_context(row, src)
            for k in ('usage_id', 'subgroup_id', 'translation_en'):
                setattr(ctx, k, notes.get(k, ''))
            key = _context_key(ctx)
            if key in incoming and incoming[key][0] == notes.get('_baseline') == _context_hash(ctx):
                digest.update(_json(dict(row)).encode())
                rebind.append(ctx.id)
                del incoming[key]
    plan = dict(add=[raw for _, raw in incoming.values()], retire=retire, restore=restore)
    if rebind:
        plan['rebind'] = rebind
    return plan


def _mark_course_example(conn, source, ctx):
    if ctx.sentence != '___':
        conn.execute('''INSERT INTO context_meta VALUES(?,?) ON CONFLICT(context_id)
                        DO UPDATE SET payload=json_patch(context_meta.payload,excluded.payload)''',
                     (ctx.id, _json(dict(_course=source, _baseline=_context_hash(ctx)))))


def _apply_course_plan(db, conn, book, source, match, plan):
    for cid in plan.get('rebind', ()):
        conn.execute('INSERT INTO book_contexts VALUES(?,?,?,?)',
                     (cid, book, match['entry_source'], match['id']))
        conn.execute("UPDATE context_meta SET payload=json_set(payload,'$.owner_book',?) WHERE context_id=?",
                     (book, cid))
    for cid in plan['retire']:
        relation_sync.invalidate_context(db,conn,cid)
    for retired, ids in [(True, plan['retire']), (False, plan['restore'])]:
        conn.executemany("UPDATE context_meta SET payload=json_set(payload,'$._retired',?) WHERE context_id=?",
                         ((int(retired), cid) for cid in ids))
    for raw in plan['add']:
        ctx = db.add_extra_context(match['entry_source'], match['id'], raw, book_id=book, connection=conn)
        _mark_course_example(conn, source, ctx)


def _choice(item):
    source = item.get('provenance', {}).get('name') or ('内置' if item.get('entry_source') == 'seed' else '本地')
    return dict(uid=item['sense_uid'], source=source,
                **{k: item.get(k) for k in ('gloss_zh', 'pos', 'cefr_level', 'domain', 'frequency_rank')})


def _upgrade_definitions(db, conn, target, decoded, previous):
    """Explicit local migrations only. Never trust an import's own assertions about its predecessor."""
    meta, entries = decoded[:2]
    prior, originals = previous[:2]
    source = meta['book_uid']
    if (not source or prior['book_uid'] != source or meta['lang'] != prior['lang'] or
            meta.get('course_schema') != holdouts.COURSE_SCHEMA or meta.get('version') == prior.get('version')):
        raise ValueError('课程升级来源或版本不匹配')
    old = {e['sense_uid']:e for e in originals}
    if len(old)!=len(entries) or old.keys()!={e['sense_uid'] for e in entries}:
        raise ValueError('课程升级义项不匹配')
    fields = ('gloss_zh','gloss_l2','extra_fields','sense_synonyms','confusables')
    for e in entries:
        uid = e['sense_uid']
        before = old[uid]
        changes = {k:e.get(k, {} if k in EXTRA else '') for k in fields if e.get(k)!=before.get(k)}
        if not changes:
            continue
        row = conn.execute('''SELECT e.*,s.lemma_uid,s.sense_uid,s.payload FROM custom_entries e
            JOIN sense_index s ON e.id=s.entry_id AND s.entry_source='custom' WHERE s.sense_uid=?''',(uid,)).fetchone()
        if not row:
            raise ValueError('找不到原课程义项')
        local = enrich(conn,db._row_to_entry(row,'custom',[]),row).model_dump(exclude={'contexts'})
        owners = [r[0] for r in conn.execute("SELECT book_id FROM book_entries WHERE entry_source='custom' AND entry_id=?",(row['id'],))]
        def bindings(item):
            return {u['id']:u['pos'] for u in item.get('extra_fields',{}).get('usages',[])}
        if (owners != [target] or local['provenance'].get('book_uid')!=source or
                any((local.get(k) or None)!=(before.get(k) or None) for k in (*fields,'headword','pos')) or
                bindings(before)!=bindings(e) or relation_sync.protect(conn,local) or
                conn.execute('''SELECT 1 FROM study_turns JOIN cards USING(card_id)
                    WHERE entry_source='custom' AND entry_id=?''',(row['id'],)).fetchone()):
            raise ValueError(f'不允许覆盖共享、已修改或正在作答的义项：{uid}')
        overlay = json.loads(row['payload'])
        overlay.update({k:v for k,v in changes.items() if k in EXTRA})
        conn.execute('UPDATE sense_index SET payload=? WHERE sense_uid=?',(_json(overlay),uid))
        local.update(changes)
        conn.execute('UPDATE custom_entries SET gloss_zh=?,gloss_l2=? WHERE id=?',
                     (local['gloss_zh'],local['gloss_l2'],row['id']))
        relation_sync.baseline(conn,local)


def _import_target(db, conn, lang, book_id, decoded, *, install=False):
    if decoded is None:
        target = db.target_book(conn, lang, book_id)
        return target, db.book_mode(conn, target)
    meta = decoded[0]
    mode = study_mode(meta.get('study_mode', 'recall'))
    if mode != 'recognition':
        target = db.target_book(conn, lang, book_id)
        if db.book_mode(conn, target) != mode:
            raise ValueError('不能将默写词书导入认读册')
        return target, mode
    if meta['lang'] != lang or (len(decoded) > 2 and decoded[2]):
        raise ValueError('认读词书语种不符或包含关系网')
    uid = _uid(meta.get('book_uid'))
    row = conn.execute('SELECT * FROM books WHERE lang=? AND portable_uid=?', (lang, uid)).fetchone()
    if row:
        if row['study_mode'] != mode or (book_id and book_id != row['id']):
            raise ValueError('认读词书已经绑定到另一本册')
        target = row['id']
        if install and row['uninstalled']:
            conn.execute('UPDATE books SET uninstalled=0,enabled=1 WHERE id=?', (target,))
    elif book_id:
        target = db.target_book(conn, lang, book_id)
        target_row = conn.execute('SELECT * FROM books WHERE id=?', (target,)).fetchone()
        if target_row['study_mode'] != mode or target_row['portable_uid']:
            raise ValueError('不能跨模式或跨来源并册')
        if install:
            conn.execute('UPDATE books SET portable_uid=? WHERE id=?', (uid, target))
    else:
        target = uuid.uuid5(uuid.NAMESPACE_URL, f'engel:recognition:{lang}:{uid}').hex
        if install:
            title = meta['title']
            if conn.execute('SELECT 1 FROM books WHERE lang=? AND title=?', (lang, title)).fetchone():
                raise ValueError('已有同名词书，请为既有词书改名后重试')
            conn.execute("INSERT INTO books(id,lang,title,kind,study_mode,portable_uid) VALUES(?,?,?,'custom',?,?)",
                         (target, lang, title, mode, uid))
    return target, mode


def _plan(db, conn, raw_text, lang, target, domain, level, decoded, *, upgrading=False, mode='recall'):
    if decoded is None:
        result = parse_batch_text(raw_text, lang, catalog_mode=True, recognition=mode=='recognition')
    else:
        meta, entries = decoded[:2]
        if meta['lang'] != lang:
            raise ValueError('词书语种不符')
        result = dict(metadata=meta, entries=[dict(e) for e in entries], errors=[], warnings=[],
                      format_detected='vbook', duplicates=[])
        if mode == 'recognition':
            for entry in entries:
                validate_recognition(entry)
    entries, meta = result['entries'], result['metadata']
    if mode == 'recognition':
        meta = result['metadata'] = {**meta, 'study_mode': mode}
    if len(entries) > MAX_ENTRIES:
        raise ValueError('请拆分为每批不超过 10 万条的词书')
    course = None
    if mode == 'recall' and decoded is not None and (meta.get('course_schema') == holdouts.COURSE_SCHEMA
                                or meta.get('book_uid') in LEGACY_COURSES or (len(decoded)>2 and decoded[2])):
        course = _uid(meta.get('book_uid'))
    domain = domain.strip() or meta.get('domain', '')
    level = (level or meta.get('level', '')).upper()
    words = list(dict.fromkeys(_normalized(e['headword']) for e in entries))
    local = _local(db, conn, lang, words)
    external = extensions(db).lookup(lang, words) if (db.seed_db_path.parent / 'extensions.db').exists() else {}
    # A dictionary ID may have been linked to an older, already studied sense.
    # Resolve aliases in one pass, including after an updated translation.
    ext_ids = [ext['sense_uid'] for records in external.values() for ext in records]
    aliases = dict(conn.execute('SELECT alias,sense_uid FROM sense_aliases WHERE alias IN (SELECT value FROM json_each(?))',
                                (_json(ext_ids),))) if ext_ids else {}
    digest = hashlib.sha256()
    if decoded is not None:
        db.relations.attach(conn)
        if len(decoded)>2 and decoded[2]:
            digest.update(_json(decoded[2]).encode())
        for row in conn.execute('''SELECT cluster_id,payload FROM net_sources
                WHERE local_id=? AND source_uid=? ORDER BY cluster_id''',(target,meta.get('book_uid'))):
            digest.update(_json(list(row)).encode())
    for obj in (target, lang, domain, level, mode, local, external, aliases):
        digest.update(_json(obj).encode())
    holdout_uids = [e['sense_uid'] for e in entries if e.get('holdout') and e.get('sense_uid')]
    active = {row[0] for row in conn.execute('''SELECT s.sense_uid FROM study_turns t
        JOIN cards c ON c.card_id=t.card_id JOIN sense_index s USING(entry_source,entry_id)
        WHERE c.card_type!='recognition' ''')} if course or holdout_uids else set()
    if holdout_uids:
        for uid, payload in conn.execute('''SELECT sense_uid,payload FROM sense_index WHERE sense_uid IN
                (SELECT value FROM json_each(?)) ORDER BY sense_uid''', (_json(holdout_uids),)):
            digest.update(_json([uid, json.loads(payload).get('_holdouts', {}).get(target)]).encode())
    result['blocked_count'] = 0
    seen = defaultdict(list)
    seen_uids = set()
    plans = []
    for i, e in enumerate(entries):
        usages.validate(e)
        key = _normalized(e['headword'])
        bare = not (e.get('gloss_zh','').strip() if mode == 'recognition' else usages.bridge_gloss(e))
        candidates = local[key]
        uid = e.get('sense_uid')
        if uid:
            if uid in seen_uids:
                raise ValueError(f'本批次义项标识重复：{uid}')
            seen_uids.add(uid)
        elif course:
            raise ValueError('课程缺少义项标识')
        matches = _match(conn, e, candidates)
        options = {c['sense_uid']: c for c in candidates}
        # Keep extension data alongside an existing snapshot, but never substitute its ID for a local one.
        for ext in external.get(key, []):
            canonical = aliases.get(ext['sense_uid'], ext['sense_uid'])
            if canonical in options:
                options[canonical] = dict(options[canonical], _extension=ext)
            else:
                options[ext['sense_uid']] = ext
        choices = sorted(options.values(), key=lambda x: _rank(x, e.get('domain') or domain, e.get('cefr_level') or level))
        if uid:
            pick = matches
            choices = [pick] if pick else []
        elif bare:
            pick = choices[0] if choices else None
        else:
            pick = matches or _sense_match(e, choices)
        chosen = pick['sense_uid'] if pick else 'new'
        conflicts = _identity_conflicts(e, pick) if uid and pick else []
        if pick and pick.get('entry_source') and _usage_conflict(e, pick):
            conflicts.append('用法定义或释义策略与本地义项冲突')
        if uid in active and not upgrading:
            conflicts.append('此题尚未提交，请完成当前题后再导入')
        blocked = bool(conflicts)
        revision = None
        if blocked:
            choices, chosen = [], None
            result['blocked_count'] += 1
            result['warnings'].append(dict(block_index=i + 1, headword_hint=e['headword'],
                                           reason=f'{uid} 已阻止导入，原记录不变：' + '；'.join(conflicts)))
        elif pick:
            incoming = options[chosen].get('_extension', e) if bare and not uid else e
            for field in ('gloss_zh', 'ipa', 'gloss_l2', 'pos', 'domain', 'cefr_level', 'morphology', 'sense_synonyms', 'confusables'):
                a, b = pick.get(field), incoming.get(field)
                if a and b and a != b and (not isinstance(a, dict) or any(k in a and a[k] != v for k,v in b.items())):
                    conflicts.append(f'{field} 保留本地值')
        if course and not blocked:
            examples = _course_examples(db, e)
            if pick and pick['entry_source'] == 'custom':
                revision = _course_plan(db, conn, target, course, pick, examples, conflicts, digest)
                if upgrading and uid in active:
                    for turn, in conn.execute('''SELECT t.payload FROM study_turns t JOIN cards c USING(card_id)
                            WHERE c.entry_id=? AND c.entry_source='custom' AND c.card_type!='recognition' ''',(pick['id'],)):
                        state = json.loads(turn)
                        cid = state.get('context_id')
                        if (not revision or state.get('mode')!='cloze' or not cid or cid.startswith(holdouts.PREFIX)
                                or cid in revision['retire'] or not conn.execute('''SELECT 1 FROM book_contexts
                                WHERE book_id=? AND context_id=? AND entry_id=?''',(target,cid,pick['id'])).fetchone()):
                            raise ValueError('正在作答的例句不能替换')
                if revision:
                    e['_example_changes'] = {k: len(v) for k, v in revision.items()}
        duplicate = not blocked and (bool(pick and pick.get('entry_source')) or (not uid and bool(_sense_match(e, seen[key]))))
        reason = '已有义项，沿用学习进度并补缺' if duplicate else ''
        e.update(_choices=[_choice(c) for c in choices], _pick=chosen, _bare=bare,
                 _pending=bare and not (pick and usages.bridge_gloss(pick)), _conflicts=conflicts, _blocked=blocked,
                 _is_duplicate=duplicate, _duplicate_reason=reason)
        if duplicate:
            result['duplicates'].append(dict(index=i, headword=e['headword'], gloss_zh=e['gloss_zh'], lang=lang, reason=reason))
        seen[key].append(e)
        plans.append(({c['sense_uid']: c for c in choices}, revision))
    digest.update(_json(result).encode())
    result['fingerprint'] = digest.hexdigest()
    return result, plans, local, course


def _attach(db, conn):
    if any(r[1]=='lex' for r in conn.execute('PRAGMA database_list')):
        return
    conn.execute('ATTACH DATABASE ? AS lex', (db.seed_db_path.resolve().as_uri() + '?mode=ro',))


def preview(db, raw_text, default_lang, book_id=None, domain='', level='', decoded=None):
    with db._connect_user() as conn:
        _attach(db, conn)
        conn.execute('BEGIN')
        target, mode = _import_target(db, conn, default_lang, book_id, decoded)
        result = _plan(db, conn, raw_text, default_lang, target, domain, level, decoded, mode=mode)[0]
        for entry in result['entries']:
            entry.pop('holdout', None)
        return result


def _selected(e, option, meta):
    data = {k: v for k, v in e.items() if not k.startswith('_')}
    ext = None
    if option:
        ext = option.get('_extension') if option.get('entry_source') else option
    if ext:
        checked, err = _finalize_entry_dict(ext, e['lang'])
        if err:
            raise ValueError(err)
        checked['provenance'] = ext['provenance']
        if not usages.bridge_gloss(data):
            # A bare row can still carry the learner's own examples and annotations.
            for k in ('entry_type', 'sense_key', 'headword'):
                data[k] = checked[k]
        data.update(_fill(data, checked, FIELDS))
        data.setdefault('sense_uid', checked['sense_uid'])
        if meta.get('study_mode') != 'recognition' and not any(x['sentence'] != '___' for x in data.get('contexts', [])):
            data['contexts'] = checked['contexts']
    if not data.get('provenance'):
        data['provenance'] = dict(kind='import', **{k: meta[k] for k in ('author', 'version', 'source', 'license_text', 'book_uid') if meta.get(k)})
    return data


def _examples(db, conn, book, src, eid, incoming):
    examples = [x for x in incoming if x['sentence'].strip() != '___']
    if not examples:
        return 0, False
    recognition = db.book_mode(conn, book) == 'recognition'
    rows = list(conn.execute('''SELECT x.* FROM custom_contexts x LEFT JOIN book_contexts b ON b.context_id=x.id
        LEFT JOIN context_meta n ON n.context_id=x.id
        WHERE x.entry_source=? AND x.entry_id=? AND coalesce(b.book_id,json_extract(n.payload,'$.owner_book'),?)=?
        AND coalesce(json_extract(n.payload,'$._retired'),0)=0''',
        (src, eid, None if recognition else book, book)))
    if src == 'seed' and not recognition:
        rows.extend(conn.execute('SELECT * FROM lex.contexts WHERE entry_id=?', (eid,)))
    known = {_context_key(x): x for x in (db._row_to_context(r, src) for r in rows)}
    count, edited = 0, False
    for raw in examples:
        ctx = db._normalize_context_item(src, eid, raw, recognition=recognition)
        key = _context_key(ctx)
        if key not in known:
            if recognition and len(known) >= 2:
                raise ValueError('每册每义项最多保留两条认读例句')
            known[key] = db.add_extra_context(src, eid, raw, book_id=book, connection=conn)
            count += 1
            continue
        old = known[key]
        row = conn.execute('SELECT payload FROM context_meta WHERE context_id=?', (old.id,)).fetchone()
        overlay = json.loads(row[0]) if row else {}
        if overlay.get('usage_id', '') != ctx.usage_id:
            raise ValueError('同一例句的 usage_id 冲突，无法合并')
        if overlay.get('_user_edited'):
            continue
        if ctx.subgroup_id and ctx.subgroup_id != overlay.get('subgroup_id',''):
            raise ValueError('同一例句的 subgroup_id 冲突，无法合并')
        base = {**vars(old), **_fill(vars(old), overlay, EXAMPLE)}
        changes = _fill(base, raw, EXAMPLE)
        if changes:
            conn.execute('INSERT OR REPLACE INTO context_meta VALUES(?,?)', (old.id, _json({**overlay, **changes})))
            edited = True
    return count, edited


def _merge(db, conn, target, match, data, skip_stage0, *, revise=False):
    usages.validate(data)
    recognition = db.book_mode(conn, target) == 'recognition'
    if recognition:
        validate_recognition(data, require_gloss=False)
    if _usage_conflict(data, match):
        raise ValueError('用法定义或释义策略与本地义项冲突')
    src, eid, uid = match['entry_source'], match['id'], match['sense_uid']
    level = data.get('cefr_level') or match.get('cefr_level')
    linked = db.link_entry(conn, target, src, eid, level or None)
    if level:
        conn.execute("UPDATE book_entries SET level=? WHERE book_id=? AND entry_source=? AND entry_id=? AND level='?'",
                     (db._level(level), target, src, eid))
    db.relations.attach(conn)
    protected = relation_sync.protect(conn,match)
    changes = {} if protected else _fill(match, data, FIELDS)
    if recognition and conn.execute("SELECT 1 FROM book_entries m JOIN books b ON b.id=m.book_id WHERE m.entry_source=? AND m.entry_id=? AND b.study_mode='recall'", (src,eid)).fetchone():
        changes = {}   # Installing a second track must not change an existing recall cue.
    if changes:
        usages.validate({**data, **match, **changes})
        if src == 'custom':
            for name, value in changes.items():
                if name in EXTRA:
                    continue
                column = name
                if name in ('cognates','morphology'):
                    column, value = name + '_json', _json(value)
                conn.execute(f'UPDATE custom_entries SET {column}=? WHERE id=?', (value, eid))
        row = conn.execute('SELECT payload FROM sense_index WHERE sense_uid=?', (uid,)).fetchone()
        overlay = json.loads(row[0])
        overlay.update({k:v for k,v in changes.items() if src == 'seed' or k in EXTRA})
        conn.execute('UPDATE sense_index SET payload=? WHERE sense_uid=?', (_json(overlay), uid))
        match.update(changes)
    db.ensure_book_card(conn, target, src, eid, match['lang'], skip_stage0=skip_stage0,
                        playable=match.get('gloss_zh','').strip() if recognition else usages.bridge_gloss(match))
    if not protected:
        relation_sync.baseline(conn,match)
    added, edited = (0, False) if revise else _examples(db, conn, target, src, eid, data.get('contexts', []))
    return linked, added, bool(changes or added or edited)


def _alias(conn, alias, uid):
    if not alias or alias == uid:
        return
    existing = _resolve_uid(conn, alias)
    if existing and existing['sense_uid'] != uid:
        raise ValueError('导入标识已指向另一义项，未改动原记录')
    if not existing:
        conn.execute('INSERT INTO sense_aliases VALUES(?,?)', (alias, uid))


def commit(db, raw_text, default_lang, book_id=None, domain='', level='', decoded=None, selections=None,
           fingerprint='', skip_duplicates=True, skip_stage0=False, *, previous=None):
    selections = selections or {}
    created, refs = [], []
    skipped = linked = added = pending = updated = 0
    retired = restored = 0
    with db._connect_user(write=True) as conn:
        if not conn.in_transaction:
            conn.execute('BEGIN IMMEDIATE')
        _attach(db, conn)
        db.relations.attach(conn)
        target, mode = _import_target(db, conn, default_lang, book_id, decoded)
        if previous is not None:
            if selections or fingerprint:
                raise ValueError('本地课程升级须整册执行')
            _upgrade_definitions(db,conn,target,decoded,previous)
        result, plans, local, course = _plan(db, conn, raw_text, default_lang, target, domain, level, decoded,
                                             upgrading=previous is not None, mode=mode)
        if previous is not None and (result['blocked_count'] or any(e['_pick']=='new' for e in result['entries'])):
            raise ValueError('升级存在冲突或未安装义项')
        if (fingerprint or selections) and fingerprint != result['fingerprint']:
            raise ValueError('内容、选项或词典已变化，请重新预览')
        if selections.keys() - {str(i) for i in range(len(plans))}:
            raise ValueError('选择的行号无效')
        meta = result['metadata']
        if mode == 'recognition' and decoded is not None:
            _import_target(db, conn, default_lang, book_id, decoded, install=True)
        for i, (e, (options, revision)) in enumerate(zip(result['entries'], plans)):
            if e['_blocked']:
                if selections.get(str(i)):
                    raise ValueError(f"义项身份冲突，不能强制合并：{e['sense_uid']}")
                continue
            picks = selections.get(str(i), [e['_pick']])
            if len(set(picks)) != len(picks) or (len(picks) > 1 and not e['_bare']):
                raise ValueError('义项选择重复或不允许多选')
            for pick in picks:
                if pick not in options and not (pick == 'new' and e['_pick'] == 'new'):
                    raise ValueError('所选义项不属于该词目')
                option = options.get(pick)
                data = _selected(e, option, meta)
                key = _normalized(data['headword'])
                if e.get('sense_uid'):
                    # For explicit IDs, 'new' stays new even after an earlier
                    # same-key row has just been inserted by this transaction.
                    match = option
                elif option and option.get('entry_source'):
                    match = next(c for c in local[key] if c['sense_uid'] == option['sense_uid'])
                else:
                    match = _match(conn, data, local[key], dictionary_suggestion=bool(option))
                if not skip_duplicates and not data.get('sense_uid') and not e['_bare'] and not fingerprint:
                    match = None  # Legacy explicit “import another copy” request.
                existing = match is not None
                if match:
                    skipped += 1
                    n, m, changed = _merge(db, conn, target, match, data, skip_stage0, revise=bool(revision))
                    if revision:
                        _apply_course_plan(db, conn, target, course, match, revision)
                        m += len(revision['add'])
                        retired += len(revision['retire'])
                        restored += len(revision['restore']) + len(revision.get('rebind', ()))
                        changed = changed or any(revision.values())
                    linked += n
                    added += m
                    _alias(conn, data.get('sense_uid'), match['sense_uid'])
                else:
                    entry, _ = db.create_custom_entry(data, skip_stage0, book_id=target, connection=conn, allow_pending=True)
                    if course:
                        for ctx in entry.contexts:
                            if ctx.sentence != '___':
                                conn.execute("INSERT OR IGNORE INTO book_contexts VALUES(?,?,'custom',?)",
                                             (ctx.id, target, entry.id))
                            _mark_course_example(conn, course, ctx)
                    created.append(entry.id)
                    match = entry.model_dump(exclude={'contexts'})
                    relation_sync.baseline(conn,match)
                    local[key].append(match)
                if option and not option.get('entry_source'):
                    _alias(conn, option['sense_uid'], match['sense_uid'])
                if existing:
                    new_test = bool(e.get('holdout')) and holdouts.install(conn, target, match['sense_uid'], e['holdout'])
                    updated += int(changed or new_test)
                pending += int(not (match.get('gloss_zh','').strip() if mode == 'recognition' else usages.bridge_gloss(match)))
                refs.append(match['sense_uid'])
        if refs:
            row = conn.execute('SELECT payload FROM book_meta WHERE book_id=?', (target,)).fetchone()
            old = json.loads(row[0]) if row else {}
            if meta or domain or level:
                fields = {**meta, 'domain': domain or meta.get('domain',''), 'level': level or meta.get('level','')}
                old.update({k:v for k,v in fields.items() if v and k not in ('title','lang','book_uid')})
                conn.execute('INSERT OR REPLACE INTO book_meta VALUES(?,?)', (target, _json(old)))
            batch = dict(book_id=target, metadata=meta, fingerprint=result['fingerprint'], senses=refs,
                         blocked_count=result['blocked_count'], retired_examples=retired, restored_examples=restored)
            conn.execute('INSERT INTO import_batches VALUES(?,?,?)',
                         (uuid.uuid4().hex, datetime.now(timezone.utc).isoformat(), _json(batch)))
        if mode == 'recognition':
            pass
        elif decoded is not None and meta.get('book_uid') and (refs or not result['entries']):
            groups = decoded[2] if len(decoded)>2 else []
            if any(g.get('lang') != default_lang for g in groups):
                raise ValueError('关系组语种与词书不符')
            excluded = {e['sense_uid'] for e in result['entries'] if e.get('sense_uid')} - set(refs)
            db.relations.import_book(meta['book_uid'],meta.get('version','1'),groups,local_id=target,
                                     conn=conn,touched=refs,excluded=excluded)
        elif refs:
            db.relations.refresh(conn,refs)
    return dict(ok=True, book_id=target, imported_count=len(created), created_ids=created, linked_count=linked, added_examples=added,
                blocked_count=result['blocked_count'], retired_examples=retired, restored_examples=restored,
                warnings=result['warnings'],
                pending_count=pending, updated_count=updated, skipped_duplicates=skipped, errors=result['errors'],
                error_count=len(result['errors']))


def export_data(db, book_id):
    # Hold the writer lock across pages so a concurrent edit cannot shift offsets.
    with db._write_lock, db._connect_user() as conn:
        book = conn.execute('SELECT * FROM books WHERE id=?', (book_id,)).fetchone()
        if not book or book['uninstalled']:
            raise ValueError('词书不存在')
        row = conn.execute('SELECT payload FROM book_meta WHERE book_id=?', (book_id,)).fetchone()
        meta = json.loads(row[0]) if row else {}
        recognition = book['study_mode'] == 'recognition'
        meta.update(title=book['title'], lang=book['lang'], book_uid=book['portable_uid'] or book_id)
        if recognition:
            meta['study_mode'] = 'recognition'
        meta.setdefault('source', book['source'])
        data = []
        while True:
            rows, total = db.library_page(book['lang'], book_id=book_id, limit=500, offset=len(data), for_export=True)
            if total > MAX_ENTRIES:
                raise ValueError('词书超过 10 万条，请分册导出')
            for row in rows:
                entry = row['entry']
                entry['contexts'] = [c for c in entry['contexts'] if row['scopes'].get(c['id'], None if recognition else book_id) == book_id]
                if recognition:
                    entry['contexts'] = [{k:v for k,v in c.items() if k not in ('valid_synonyms','synonym_notes')} for c in entry['contexts']]
                if row['book_levels'].get(book_id) not in (None, '?'):
                    entry['cefr_level'] = row['book_levels'][book_id]
                data.append(entry)
            if not rows or len(data) >= total:
                if not recognition:
                    holdouts.attach_for_export(conn, book_id, data)
                return meta, data
