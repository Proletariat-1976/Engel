"""Resolve dictionary suggestions into permanent local senses. Never schedule a dictionary row."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import re
import uuid

from app.core import holdouts, migrations, usages, relation_sync, wordbook_catalog
from app.core.books import IN_SCOPE, LEVELS
from app.core.exchange import MAX_ENTRIES, _uid, study_mode, validate_recognition
from app.core.extensions import Extensions
from app.core.importer import _finalize_entry_dict, _normalized, _normalized_pos, _sense_match, parse_batch_text
from app.core.models import EntryItem

EXTRA = ('domain', 'sense_synonyms', 'confusables', 'extra_fields', 'provenance')
FIELDS = ('pos', 'cefr_level', 'ipa', 'frequency_rank', 'gloss_zh', 'gloss_l2', 'etymology_note',
          'morphology', 'cognates', *EXTRA)
EXAMPLE = ('translation_zh', 'translation_en', 'collocation_hint', 'tense_hint', 'valid_synonyms', 'synonym_notes')
LEGACY_COURSES = {'viss-en-basic-trial', 'viss-en-basic-pilot100', 'viss-en-basic-full', 'book_basic_de_en_100_pilot'}
REVISION_FIELDS = ('gloss_zh','gloss_l2','ipa','morphology','extra_fields','sense_synonyms','confusables')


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


def entry_gloss(item, mode='recall'):
    """Use the active track's required gloss, without falling back to another language."""
    if mode == 'recognition':
        return (item.get('gloss_zh') or '').strip()
    return usages.bridge_gloss(item)


def _display_gloss(item, mode):
    gloss = entry_gloss(item, mode)
    if gloss or mode == 'recognition':
        return gloss
    return (item.get('gloss_zh') or '').strip() or (item.get('gloss_l2') or '').strip()


def _rank(item, domain, level, mode):
    lev = (item.get('cefr_level') or '').upper()
    distance = abs(LEVELS.index(lev) - LEVELS.index(level)) if lev in LEVELS[:-1] and level in LEVELS[:-1] else 7
    return (not entry_gloss(item, mode), bool(domain) and _normalized(item.get('domain') or '') != _normalized(domain),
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


def _choice(item, mode):
    source = item.get('provenance', {}).get('name') or ('内置' if item.get('entry_source') == 'seed' else '本地')
    return dict(uid=item['sense_uid'], source=source, gloss_bridge=_display_gloss(item, mode),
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
    fields = REVISION_FIELDS
    for e in entries:
        uid = e['sense_uid']
        before = old[uid]
        def value(item, k):
            return item.get(k) or ({} if k in EXTRA or k == 'morphology' else '')
        changes = {k:value(e, k) for k in fields if value(e, k)!=value(before, k)}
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
        _replace_fields(conn, local, changes)


def _replace_fields(conn, match, changes):
    for key, value in changes.items():
        if key in EXTRA:
            continue
        column = key + '_json' if key == 'morphology' else key
        conn.execute(f'UPDATE custom_entries SET {column}=? WHERE id=?',
                     (_json(value) if key == 'morphology' else value, match['id']))
    row = conn.execute('SELECT payload FROM sense_index WHERE sense_uid=?', (match['sense_uid'],)).fetchone()
    overlay = json.loads(row[0])
    overlay.update({k: v for k, v in changes.items() if k in EXTRA})
    conn.execute('UPDATE sense_index SET payload=? WHERE sense_uid=?', (_json(overlay), match['sense_uid']))
    match.update(changes)
    relation_sync.baseline(conn,match)


def _revision_source(conn, target, course, incoming, local):
    origin = local.get('provenance', {})
    if origin.get('book_uid'):
        return origin['book_uid'] == course
    # Editorial books retain the row's upstream citation instead of a book_uid.
    # Require both the same citation and an existing course-owned example.
    if (origin.get('kind') != 'editorial' or not origin.get('source_id')
            or not origin.get('name') or origin != incoming.get('provenance')):
        return False
    return conn.execute('''SELECT 1 FROM book_contexts b JOIN context_meta n USING(context_id)
        WHERE b.entry_source='custom' AND b.entry_id=? AND b.book_id=?
        AND json_extract(n.payload,'$._course')=? AND json_extract(n.payload,'$._baseline') IS NOT NULL
        AND NOT coalesce(json_extract(n.payload,'$._retired'),0) LIMIT 1''',
        (local['id'], target, course)).fetchone() is not None


def _field_revision(conn, target, course, incoming, local):
    changes = {k: incoming[k] for k in REVISION_FIELDS if k in incoming and incoming[k] != local.get(k)}
    if not changes:
        return {}, ''
    uid = local['sense_uid']
    owners = conn.execute('SELECT book_id FROM book_entries WHERE entry_source=? AND entry_id=?',
                          (local['entry_source'], local['id'])).fetchall()
    baseline = conn.execute('SELECT payload_hash,user_edited FROM entry_baselines WHERE entry_key=?', (uid,)).fetchone()
    def bindings(e):
        return {u['id']:u['pos'] for u in e.get('extra_fields',{}).get('usages', [])}
    if (not _same_course(conn, target, course, local) or [r[0] for r in owners] != [target]
            or not _revision_source(conn, target, course, incoming, local) or not baseline
            or (changes.keys() & {'extra_fields'} and bindings(incoming)!=bindings(local))
            or conn.execute('''SELECT 1 FROM study_turns JOIN cards USING(card_id)
                WHERE entry_source=? AND entry_id=?''', (local['entry_source'], local['id'])).fetchone()):
        return {}, '修订字段保留本地值（义项共享、已编辑、正在作答、用法结构改变或来源无法确认）'
    if baseline[1]:
        # Explicitly edited definitions take precedence. Keep structural changes
        # visible to the normal identity/usage checks, even on an edited card.
        def without_glosses(item):
            extra = {k:v for k,v in item.get('extra_fields', {}).items() if k != 'gloss_en'}
            return {**extra, 'usages': [{k:v for k,v in u.items() if k not in ('gloss_zh','gloss_l2','gloss_en')}
                                        for u in extra.get('usages', [])]}
        if without_glosses(local) == without_glosses(incoming):
            for k in changes:
                incoming[k] = local[k]
        return {}, '已手动编辑，修订字段保留本地值'
    if baseline[0] != relation_sync.entry_hash(local):
        return {}, '修订字段保留本地值（原始记录已变化）'
    usages.validate({**local, **changes, 'contexts':incoming.get('contexts', [])})
    return changes, ''


def _roots_only(decoded):
    return bool(decoded and len(decoded)>3 and decoded[3] and not decoded[1] and not decoded[2])


def _official_course(uid):
    return wordbook_catalog.is_official_uid(uid)


def _original_book(conn, lang, source, fallback):
    bound = conn.execute(
        "SELECT id FROM books WHERE lang=? AND portable_uid=? AND uninstalled=0 AND study_mode='recall' AND kind!='personal'",
        (lang, source),
    ).fetchone()
    if bound:
        return bound[0]
    rows = conn.execute('''SELECT DISTINCT b.id FROM books b JOIN import_batches i
        ON json_extract(i.payload,'$.book_id')=b.id WHERE b.lang=? AND b.uninstalled=0
        AND b.kind!='personal' AND b.study_mode='recall' AND json_extract(i.payload,'$.metadata.book_uid')=?''', (lang,source))
    targets = [row[0] for row in rows if _course_source(conn,row[0]) == source
               and wordbook_catalog.source_uids(conn, row[0]) == {source}]
    if len(targets) > 1:
        raise ValueError('有多本同来源词书，请手动选择要更新的原册')
    return targets[0] if targets else fallback


def _resolve_recall_title(conn, lang, title, uid):
    if not conn.execute('SELECT 1 FROM books WHERE lang=? AND title=?', (lang, title)).fetchone():
        return title
    candidate = f'{title}（{uid}）'[:50]
    if not conn.execute('SELECT 1 FROM books WHERE lang=? AND title=?', (lang, candidate)).fetchone():
        return candidate
    for index in range(2, 100):
        numbered = f'{title[:44]} ({index})'
        if not conn.execute('SELECT 1 FROM books WHERE lang=? AND title=?', (lang, numbered)).fetchone():
            return numbered
    raise ValueError('已有同名词书，请先重命名后再导入')


def _import_target(db, conn, lang, book_id, decoded, *, install=False, prefer_package_target=False):
    # A standalone index has no book membership. Keep the ordinary fallback
    # for the UI's return link without creating or restoring a recognition book.
    if _roots_only(decoded):
        return db.target_book(conn, lang), 'recall'
    if decoded is None:
        target = db.target_book(conn, lang, book_id, capture=True)
        return target, db.book_mode(conn, target)
    meta = decoded[0]
    if meta['lang'] != lang:
        raise ValueError('词书语种不符')
    mode = study_mode(meta.get('study_mode', 'recall'))
    if mode == 'recognition' and len(decoded) > 2 and decoded[2]:
        raise ValueError('认读词书语种不符或包含关系网')
    uid = _uid(meta.get('book_uid'))
    if book_id == f'personal_{lang}':
        raise ValueError('成品词书（.vbook）须独立成册，不能导入个人词本')
    if mode != 'recognition':
        if book_id is None or prefer_package_target:
            matched = _original_book(conn, lang, uid, None)
            if matched == f'personal_{lang}':
                matched = None
            if matched is None:
                row = conn.execute("SELECT * FROM books WHERE lang=? AND portable_uid=? AND kind!='personal'", (lang, uid)).fetchone()
                if row and row['study_mode'] != mode:
                    raise ValueError('不能将默写词书导入认读册')
                if row and not row['uninstalled']:
                    matched = row['id']
            if matched:
                if install:
                    row = conn.execute('SELECT portable_uid, kind FROM books WHERE id=?', (matched,)).fetchone()
                    if row and row['kind'] != 'personal' and row['portable_uid'] is None and not conn.execute(
                        'SELECT 1 FROM books WHERE lang=? AND portable_uid=? AND id!=?', (lang, uid, matched)
                    ).fetchone():
                        conn.execute('UPDATE books SET portable_uid=? WHERE id=?', (uid, matched))
                return matched, mode
            target = uuid.uuid5(uuid.NAMESPACE_URL, f'engel:recall:{lang}:{uid}').hex
            if conn.execute('SELECT 1 FROM books WHERE id=?', (target,)).fetchone():
                target = uuid.uuid4().hex
            title = _resolve_recall_title(conn, lang, meta['title'], uid)
            if install:
                conn.execute(
                    "INSERT INTO books(id,lang,title,kind,enabled,level,study_mode,portable_uid) VALUES(?,?,?,'custom',1,'',?,?)",
                    (target, lang, title, mode, uid),
                )
            return target, mode
        target = db.target_book(conn, lang, book_id)
        target_row = conn.execute('SELECT * FROM books WHERE id=?', (target,)).fetchone()
        if target_row['study_mode'] != mode:
            raise ValueError('不能将默写词书导入认读册')
        if target_row['portable_uid'] and target_row['portable_uid'] != uid:
            raise ValueError('该词书已绑定其他来源，不能混装不同词书包')
        existing_course = _course_source(conn, target)
        if (existing_course and existing_course != uid) or wordbook_catalog.source_uids(conn, target) - {uid}:
            raise ValueError('该词书已绑定其他来源，不能混装不同词书包')
        if install and not target_row['portable_uid'] and not conn.execute(
            'SELECT 1 FROM books WHERE lang=? AND portable_uid=? AND id!=?', (lang, uid, target)
        ).fetchone():
            conn.execute('UPDATE books SET portable_uid=? WHERE id=?', (uid, target))
        return target, mode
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
        _recognition_title(conn, lang, meta['title'])
        if install:
            conn.execute("INSERT INTO books(id,lang,title,kind,study_mode,portable_uid) VALUES(?,?,?,'custom',?,?)",
                         (target, lang, meta['title'], mode, uid))
    return target, mode


def _recognition_title(conn, lang, title):
    row = conn.execute('SELECT uninstalled FROM books WHERE lang=? AND title=?', (lang, title)).fetchone()
    if row:
        if row[0]:
            raise ValueError('有一本已移除的同名词书但来源不同。请选择现有的空认读册，或新建不同书名的认读册作为目标。')
        raise ValueError('已有同名词书，请改名或选择未绑定来源的认读册作为目标')


def _plan(db, conn, raw_text, lang, target, domain, level, decoded, *, upgrading=False, mode='recall', revise_fields=False):
    if decoded is None:
        result = parse_batch_text(raw_text, lang, catalog_mode=True, recognition=mode=='recognition')
        # A pasted TXT export must not turn its destination into a package.
        result['metadata'].pop('book_uid', None)
    else:
        meta, entries = decoded[:2]
        if meta['lang'] != lang:
            raise ValueError('词书语种不符')
        wordbook_catalog.check_min_app_version(meta.get('min_app_version'))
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
    installed_course = _course_source(conn, target) if course else None
    if course and installed_course == course:
        row = conn.execute('''SELECT json_extract(payload,'$.metadata.version') FROM import_batches
            WHERE json_extract(payload,'$.book_id')=? AND json_extract(payload,'$.metadata.book_uid')=?
            ORDER BY rowid DESC LIMIT 1''', (target,course)).fetchone()
        if row and row[0]:
            current, incoming = str(row[0]), str(meta.get('version',''))
            result['installed_version'] = current
            current_v = wordbook_catalog.parse_semver(current)
            incoming_v = wordbook_catalog.parse_semver(incoming)
            if current_v and incoming_v and incoming_v < current_v:
                raise ValueError(f'原册版本 {current} 高于导入版本 {incoming}。请使用新版词书，回退请恢复升级前的档案备份')
    result['can_revise_fields'] = bool(course and installed_course == course and meta.get('version') and conn.execute('''SELECT 1 FROM import_batches
        WHERE json_extract(payload,'$.book_id')=? AND json_extract(payload,'$.metadata.book_uid')=?
        AND json_extract(payload,'$.metadata.version')!=? LIMIT 1''', (target, course, meta['version'])).fetchone())
    # Batch previews opt into revisions only after this transaction establishes eligibility.
    if revise_fields is None:
        revise_fields = result['can_revise_fields']
    if revise_fields and not result['can_revise_fields']:
        raise ValueError('显式修订仅用于同一本已导入课程的新旧版本，不能用来跨来源覆盖词条')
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
        if len(decoded)>3 and decoded[3]:
            package = decoded[3]
            digest.update(_json(package).encode())
            result['root_summary'] = dict(nodes=len(package['roots']), edges=len(package['entry_roots']),
                                          cognates=len(package.get('cognates', [])), only=_roots_only(decoded))
        for row in conn.execute('''SELECT cluster_id,payload FROM net_sources
                WHERE local_id=? AND source_uid=? ORDER BY cluster_id''',(target,meta.get('book_uid'))):
            digest.update(_json(list(row)).encode())
    for obj in (target, lang, domain, level, mode, local, external, aliases, revise_fields):
        digest.update(_json(obj).encode())
    holdout_uids = {e['sense_uid'] for e in entries if e.get('holdout') and e.get('sense_uid')}
    from app.core.training import turn_source_available
    active = {row['sense_uid'] for row in conn.execute(f'''SELECT c.*, s.sense_uid, t.payload AS turn,
        {IN_SCOPE} AS in_scope FROM study_turns t
        JOIN cards c ON c.card_id=t.card_id JOIN sense_index s USING(entry_source,entry_id)
        WHERE c.card_type!='recognition' ''') if turn_source_available(db, row, conn=conn)} if course or holdout_uids else set()
    saved_holdouts = _book_holdouts(conn, target) if mode == 'recall' else {}
    projected = _book_examples(db, conn, target) if (saved_holdouts or holdout_uids) else None
    if projected is not None:
        digest.update(_json([saved_holdouts, projected]).encode())
    result['blocked_count'] = 0
    seen = defaultdict(list)
    seen_uids = set()
    plans = []
    for i, e in enumerate(entries):
        usages.validate(e)
        if mode == 'recall':
            for j, raw in enumerate(e.get('contexts', []), 1):
                try:
                    db._normalize_context_item('custom', '', raw, default_target=e['headword'], default_id='preview')
                except ValueError as exc:
                    raise ValueError(f'第 {i + 1} 条「{e["headword"]}」例句 {j}：{exc}') from exc
        key = _normalized(e['headword'])
        bare = not entry_gloss(e, mode)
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
        choices = sorted(options.values(), key=lambda x: _rank(x, e.get('domain') or domain, e.get('cefr_level') or level, mode))
        if uid:
            pick = matches
            choices = [pick] if pick else []
        elif bare:
            pick = choices[0] if choices else None
        else:
            pick = matches or _sense_match(e, choices)
        chosen = pick['sense_uid'] if pick else 'new'
        changes, protect_reason = _field_revision(conn, target, course, e, pick) if revise_fields and uid and pick else ({}, '')
        effective_pick = {**pick, **changes} if changes else pick
        conflicts = _identity_conflicts(e, effective_pick) if uid and pick else []
        if pick and pick.get('entry_source') and _usage_conflict(e, effective_pick):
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
                a, b = effective_pick.get(field), incoming.get(field)
                if a and b and a != b and (not isinstance(a, dict) or any(k in a and a[k] != v for k,v in b.items())):
                    conflicts.append(f'{field} 保留本地值')
            if changes:
                e['_field_changes'] = sorted(changes)
            if protect_reason:
                conflicts.append(protect_reason)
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
        if not blocked:
            if not revision and pick and pick.get('entry_source'):
                try:
                    _example_merge_plan(db, conn, target, pick['entry_source'], pick['id'], e.get('contexts', []),
                                        recognition=mode == 'recognition', digest=digest, notes=conflicts)
                except ValueError as exc:
                    raise ValueError(f'第 {i + 1} 条「{e["headword"]}」：{exc}') from exc
            if projected is not None:
                out_uid = pick['sense_uid'] if pick and pick.get('entry_source') else uid or f'#{i + 1}:{e["headword"]}'
                if out_uid not in projected and pick and pick.get('entry_source'):
                    projected[out_uid] = _examples_for_membership(db, conn, target, pick['entry_source'], pick['id'])
                contexts = projected.setdefault(out_uid, [])
                if revision:
                    retired = set(revision['retire'])
                    contexts[:] = [c for c in contexts if c['id'] not in retired]
                    contexts.extend(_project_contexts(db, conn, revision['restore'] + revision.get('rebind', [])))
                incoming = revision['add'] if revision else e.get('contexts', [])
                contexts.extend(_example_for_projection(db._normalize_context_item(
                    'custom', '', raw, default_target=e['headword'], default_id='preview'))
                    for raw in incoming if raw['sentence'].strip() != '___')
                if e.get('holdout'):
                    holdouts.validate(e['holdout'])
                    saved_holdouts[out_uid] = e['holdout']
                elif course and _same_course(conn, target, course, pick, installed_course=installed_course):
                    if saved_holdouts.pop(out_uid, None):
                        conflicts.append('整册修订：移除此义项原有的留出题')
            if conflicts or changes:
                result['warnings'].append(dict(block_index=i + 1, headword_hint=e['headword'],
                    reason='；'.join((['将修订：' + '、'.join(sorted(changes))] if changes else []) + conflicts)))
        duplicate = not blocked and (bool(pick and pick.get('entry_source')) or (not uid and bool(_sense_match(e, seen[key]))))
        reason = '已有义项，沿用学习进度并补缺' if duplicate else ''
        e.update(_choices=[_choice(c, mode) for c in choices], _pick=chosen, _bare=bare, _gloss=_display_gloss(e, mode),
                 _pending=bare and not (pick and entry_gloss(pick, mode)), _conflicts=conflicts, _blocked=blocked,
                 _is_duplicate=duplicate, _duplicate_reason=reason)
        if duplicate:
            result['duplicates'].append(dict(index=i, headword=e['headword'], gloss_zh=e['gloss_zh'], lang=lang, reason=reason))
        seen[key].append(e)
        plans.append(({c['sense_uid']: c for c in choices}, revision, changes))
    if projected is not None:
        _check_projected_holdouts(projected, saved_holdouts)
    digest.update(_json(result).encode())
    result['fingerprint'] = digest.hexdigest()
    return result, plans, local, course


def _attach(db, conn):
    if any(r[1]=='lex' for r in conn.execute('PRAGMA database_list')):
        return
    conn.execute('ATTACH DATABASE ? AS lex', (db.seed_db_path.resolve().as_uri() + '?mode=ro',))


def preview(db, raw_text, default_lang, book_id=None, domain='', level='', decoded=None, *, revise_fields=False, prefer_package_target=False):
    with db._connect_user() as conn:
        _attach(db, conn)
        if not conn.in_transaction:
            conn.execute('BEGIN')
        target, mode = _import_target(db, conn, default_lang, book_id, decoded, prefer_package_target=prefer_package_target)
        result = _plan(db, conn, raw_text, default_lang, target, domain, level, decoded, mode=mode, revise_fields=revise_fields)[0]
        row = conn.execute('SELECT title,uninstalled FROM books WHERE id=?', (target,)).fetchone()
        title = row[0] if row else _resolve_recall_title(conn, default_lang, decoded[0]['title'], decoded[0]['book_uid']) if decoded and decoded[0].get('study_mode', 'recall') != 'recognition' else decoded[0]['title']
        result['target_book'] = dict(id=target, title=title,
                                     action='restore' if row and row[1] else 'merge' if row else 'create')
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


def _same_course(conn, target, course, match, *, installed_course=None):
    if not match or match.get('entry_source') != 'custom':
        return False
    if not conn.execute('SELECT 1 FROM book_entries WHERE book_id=? AND entry_source=? AND entry_id=?',
                        (target, match['entry_source'], match['id'])).fetchone():
        return False
    return (installed_course or _course_source(conn, target)) == course


def _course_source(conn, target):
    row = conn.execute('SELECT payload FROM book_meta WHERE book_id=?', (target,)).fetchone()
    if row:
        bound = json.loads(row[0]).get('course_source_uid')
        if bound:
            return bound
    # Earlier installations recorded the source in batch metadata, not book_meta.
    row = conn.execute('''SELECT json_extract(payload,'$.metadata.book_uid') FROM import_batches
        WHERE json_extract(payload,'$.book_id')=? AND
        (json_extract(payload,'$.metadata.course_schema')=? OR
        json_extract(payload,'$.metadata.book_uid') IN (SELECT value FROM json_each(?))) ORDER BY rowid LIMIT 1''',
        (target, holdouts.COURSE_SCHEMA, _json(sorted(LEGACY_COURSES)))).fetchone()
    return row[0] if row else None


def _book_holdouts(conn, book):
    return {uid: data for uid, raw in conn.execute('''SELECT s.sense_uid,s.payload FROM book_entries m
        JOIN sense_index s USING(entry_source,entry_id) WHERE m.book_id=? AND json_type(s.payload,'$._holdouts')='object'
        ORDER BY s.sense_uid''', (book,)) if (data := json.loads(raw)['_holdouts'].get(book))}


def _example_for_projection(ctx):
    return dict(id=ctx.id, sentence=ctx.sentence, target_form=ctx.target_form, blank_answers=ctx.blank_answers)


def _examples_for_membership(db, conn, book, src, eid):
    rows = list(conn.execute('''SELECT x.* FROM custom_contexts x LEFT JOIN book_contexts b ON b.context_id=x.id
        LEFT JOIN context_meta n ON n.context_id=x.id WHERE x.entry_source=? AND x.entry_id=?
        AND coalesce(b.book_id,json_extract(n.payload,'$.owner_book'),?)=?
        AND coalesce(json_extract(n.payload,'$._retired'),0)=0 ORDER BY x.id''', (src, eid, book, book)))
    if src == 'seed':
        rows.extend(conn.execute('SELECT * FROM lex.contexts WHERE entry_id=? ORDER BY id', (eid,)))
    return [_example_for_projection(db._row_to_context(row, src)) for row in rows]


def _book_examples(db, conn, book):
    result = defaultdict(list)
    rows = conn.execute('''SELECT x.*,s.sense_uid FROM book_entries m JOIN sense_index s USING(entry_source,entry_id)
        JOIN custom_contexts x USING(entry_source,entry_id) LEFT JOIN book_contexts b ON b.context_id=x.id
        LEFT JOIN context_meta n ON n.context_id=x.id WHERE m.book_id=?
        AND coalesce(b.book_id,json_extract(n.payload,'$.owner_book'),?)=?
        AND coalesce(json_extract(n.payload,'$._retired'),0)=0 ORDER BY x.id''', (book, book, book))
    for row in rows:
        result[row['sense_uid']].append(_example_for_projection(db._row_to_context(row, row['entry_source'])))
    for row in conn.execute('''SELECT x.*,s.sense_uid FROM book_entries m JOIN sense_index s USING(entry_source,entry_id)
        JOIN lex.contexts x ON x.entry_id=m.entry_id WHERE m.book_id=? AND m.entry_source='seed' ORDER BY x.id''', (book,)):
        result[row['sense_uid']].append(_example_for_projection(db._row_to_context(row, 'seed')))
    return result


def _project_contexts(db, conn, ids):
    if not ids:
        return []
    return [_example_for_projection(db._row_to_context(row, row['entry_source'])) for row in conn.execute(
        'SELECT * FROM custom_contexts WHERE id IN (SELECT value FROM json_each(?))', (_json(ids),))]


def _check_projected_holdouts(contexts, saved):
    if saved:
        holdouts.check_separation([dict(sense_uid=uid, contexts=contexts.get(uid, []),
            **({'holdout': saved[uid]} if uid in saved else {})) for uid in sorted(contexts.keys() | saved.keys())])


def _example_merge_plan(db, conn, book, src, eid, incoming, *, recognition, digest=None, notes=None):
    examples = [x for x in incoming if x['sentence'].strip() != '___']
    if not examples:
        return [], []
    rows = list(conn.execute('''SELECT x.*,b.book_id AS owner,n.payload FROM custom_contexts x LEFT JOIN book_contexts b ON b.context_id=x.id
        LEFT JOIN context_meta n ON n.context_id=x.id
        WHERE x.entry_source=? AND x.entry_id=? AND coalesce(b.book_id,json_extract(n.payload,'$.owner_book'),?)=?
        AND coalesce(json_extract(n.payload,'$._retired'),0)=0''',
        (src, eid, None if recognition else book, book)))
    if src == 'seed' and not recognition:
        rows.extend(conn.execute('SELECT * FROM lex.contexts WHERE entry_id=?', (eid,)))
    if digest is not None:
        for row in sorted(rows, key=lambda r: r['id']):
            digest.update(_json(dict(row)).encode())
    dedupe = (lambda c: ' '.join(c.sentence.casefold().split())) if recognition else _context_key
    known = {dedupe(db._row_to_context(r, src)): r for r in rows}
    additions, changesets = [], []
    for raw in examples:
        ctx = db._normalize_context_item(src, eid, raw, recognition=recognition, default_id='preview')
        key = dedupe(ctx)
        if key not in known:
            if recognition and len(known) >= 2:
                raise ValueError('每册每义项最多保留两条认读例句')
            known[key] = None
            additions.append(raw)
            continue
        row = known[key]
        if row is None:
            continue
        old = db._row_to_context(row, src)
        overlay = json.loads(row['payload'] or '{}') if 'payload' in row.keys() else {}
        if overlay.get('usage_id', '') != ctx.usage_id:
            raise ValueError('同一例句的 usage_id 冲突，无法合并')
        if ctx.subgroup_id and ctx.subgroup_id != overlay.get('subgroup_id',''):
            raise ValueError('同一例句的 subgroup_id 冲突，无法合并')
        base = {**vars(old), **_fill(vars(old), overlay, EXAMPLE)}
        changes = _fill(base, raw, EXAMPLE)
        if overlay.get('_user_edited') or 'owner' not in row.keys() or row['owner'] != book:
            if changes and notes is not None:
                notes.append('共享或个人例句保留原样（' + '、'.join(sorted(changes)) + '）')
            continue
        if changes:
            changesets.append((old.id, _json({**overlay, **changes})))
    return additions, changesets


def _examples(db, conn, book, src, eid, incoming):
    additions, changes = _example_merge_plan(db, conn, book, src, eid, incoming,
                                             recognition=db.book_mode(conn, book) == 'recognition')
    conn.executemany('INSERT OR REPLACE INTO context_meta VALUES(?,?)', changes)
    for raw in additions:
        db.add_extra_context(src, eid, raw, book_id=book, connection=conn)
    return len(additions), bool(changes)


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
                         playable=entry_gloss(match, 'recognition' if recognition else 'recall'))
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
           fingerprint='', skip_duplicates=True, skip_stage0=False, *, previous=None, revise_fields=False, prefer_package_target=False):
    selections = selections or {}
    created, words, refs = [], [], []
    skipped = linked = added = pending = updated = 0
    retired = restored = 0
    with db._connect_user(write=True) as conn:
        if not conn.in_transaction:
            conn.execute('BEGIN IMMEDIATE')
        _attach(db, conn)
        db.relations.attach(conn)
        clean_before = db.relations._is_clean(conn)
        target, mode = _import_target(db, conn, default_lang, book_id, decoded, prefer_package_target=prefer_package_target)
        if previous is not None:
            if selections or fingerprint:
                raise ValueError('本地课程升级须整册执行')
            _upgrade_definitions(db,conn,target,decoded,previous)
        result, plans, local, course = _plan(db, conn, raw_text, default_lang, target, domain, level, decoded,
                                             upgrading=previous is not None, mode=mode, revise_fields=revise_fields)
        if revise_fields and not fingerprint:
            raise ValueError('请先预览要应用的同来源修订')
        if result.get('installed_version') and result['blocked_count']:
            raise ValueError('原册存在未交卷的题目或义项冲突，整册更新已停止。请先交卷或核对预览中的冲突')
        if previous is not None and (result['blocked_count'] or any(e['_pick']=='new' for e in result['entries'])):
            raise ValueError('升级存在冲突或未安装义项')
        if (fingerprint or selections) and fingerprint != result['fingerprint']:
            raise ValueError('内容、选项或词典已变化，请重新预览')
        if selections.keys() - {str(i) for i in range(len(plans))}:
            raise ValueError('选择的行号无效')
        meta = result['metadata']
        if decoded is not None and not _roots_only(decoded):
            _import_target(db, conn, default_lang, book_id, decoded, install=True,
                           prefer_package_target=prefer_package_target)
        accepted = set()
        for i, (e, (options, revision, fields)) in enumerate(zip(result['entries'], plans)):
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
                    remove_holdout = course and not e.get('holdout') and _same_course(conn, target, course, match)
                    if fields:
                        _replace_fields(conn, match, fields)
                    n, m, changed = _merge(db, conn, target, match, data, skip_stage0, revise=bool(revision))
                    changed = changed or bool(fields)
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
                    # _import_target already validated the destination for this entire batch.
                    entry, _ = db._create_book_entry(conn, target, data, skip_stage0, allow_pending=True)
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
                    new_test = bool(e.get('holdout') or remove_holdout) and holdouts.install(conn, target, match['sense_uid'], e.get('holdout'))
                    updated += int(changed or new_test)
                pending += int(not entry_gloss(match, mode))
                words.append(match['headword'])
                refs.append(match['sense_uid'])
                if e.get('sense_uid'):
                    accepted.add(e['sense_uid'])
        if refs:
            saved = _book_holdouts(conn, target) if mode == 'recall' else {}
            if saved:
                _check_projected_holdouts(_book_examples(db, conn, target), saved)
            row = conn.execute('SELECT payload FROM book_meta WHERE book_id=?', (target,)).fetchone()
            old = json.loads(row[0]) if row else {}
            if meta or domain or level:
                prior_course = _course_source(conn, target) if course else None
                fields = {**meta, 'domain': domain or meta.get('domain',''), 'level': level or meta.get('level','')}
                old.update({k:v for k,v in fields.items() if v and k not in ('title','lang','book_uid')})
                if prior_course or course:
                    old['course_source_uid'] = prior_course or course
                conn.execute('INSERT OR REPLACE INTO book_meta VALUES(?,?)', (target, _json(old)))
            batch = dict(book_id=target, metadata=meta, fingerprint=result['fingerprint'], senses=refs,
                         blocked_count=result['blocked_count'], retired_examples=retired, restored_examples=restored)
            conn.execute('INSERT INTO import_batches VALUES(?,?,?)',
                         (uuid.uuid4().hex, datetime.now(timezone.utc).isoformat(), _json(batch)))
        if mode == 'recognition' or result.get('root_summary', {}).get('only'):
            pass
        elif decoded is not None and meta.get('book_uid') and (refs or not result['entries']):
            groups = decoded[2] if len(decoded)>2 else []
            if any(g.get('lang') != default_lang for g in groups):
                raise ValueError('关系组语种与词书不符')
            excluded = {e['sense_uid'] for e in result['entries'] if e.get('sense_uid')} - set(refs)
            network = db.relations.import_book(meta['book_uid'],meta.get('version','1'),groups,local_id=target,
                                               conn=conn,touched=refs,excluded=excluded)
            deferred = network.get('deferred_headwords')
            if deferred:
                result['warnings'].append(dict(headword_hint='、'.join(deferred[:3]),
                    reason=f'已安装的其他词书中有 {len(deferred)} 个词缺少对应用法。相关跨册关系已保留，补齐用法后自动生效。'))
        elif refs:
            db.relations.refresh(conn,refs)
        if decoded and len(decoded)>3 and decoded[3] and (refs or not result['entries']):
            db.roots.import_package(decoded[3], conn=conn, accepted=accepted if result['entries'] else None)
        if clean_before and mode != 'recognition':
            db.relations._mark_clean(conn)
    return dict(ok=True, book_id=target, imported_count=len(created), created_ids=created, linked_count=linked, added_examples=added,
                blocked_count=result['blocked_count'], retired_examples=retired, restored_examples=restored,
                warnings=result['warnings'],
                pending_count=pending, updated_count=updated, skipped_duplicates=skipped, errors=result['errors'],
                error_count=len(result['errors']), _words=list(dict.fromkeys(words)))


def export_data(db, book_id):
    # Hold the writer lock across pages so a concurrent edit cannot shift offsets.
    with db._write_lock, db._connect_user() as conn:
        book = conn.execute('SELECT * FROM books WHERE id=?', (book_id,)).fetchone()
        if not book or book['uninstalled']:
            raise ValueError('词书不存在')
        row = conn.execute('SELECT payload FROM book_meta WHERE book_id=?', (book_id,)).fetchone()
        meta = json.loads(row[0]) if row else {}
        meta.pop('course_source_uid', None)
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
