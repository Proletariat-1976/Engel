"""One fresh cloze per mastered concept. Never add these to EntryItem.contexts."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import timedelta

from app.core import usages
from app.core.books import ENABLED
from app.core.models import ContextItem
from app.core.scheduler import MASTERY_DAYS, parse_utc

PREFIX = 'holdout:'
COURSE_SCHEMA = 'four-plus-one-v1'


def keys(ctx: dict) -> tuple[str, str]:
    """Same gap under a new answer, or same sentence with a new gap, is not fresh."""
    text = ctx['sentence']
    filled = text
    for answer in ctx.get('blank_answers') or [ctx['target_form']]:
        filled = filled.replace('___', answer, 1)

    def norm(s):
        return ' '.join(re.findall(r'\w+', unicodedata.normalize('NFKC', s).casefold()))
    return norm(text), norm(filled)


def check_separation(entries):
    """Linear across a book, including cross-sense reuse and punctuation variants."""
    reserved = {}
    for entry in entries:
        if 'holdout' not in entry:
            continue
        for key in enumerate(keys(entry['holdout'])):
            if key in reserved:
                raise ValueError(f"留出题重复：{reserved[key]} / {entry['sense_uid']}")
            reserved[key] = entry['sense_uid']
    if reserved:
        for entry in entries:
            for ctx in entry.get('contexts', []):
                for key in enumerate(keys(ctx)):
                    if key in reserved:
                        raise ValueError(f"留出题与训练句重复：{reserved[key]} / {entry['sense_uid']}")


def validate(data: dict):
    if not isinstance(data, dict):
        raise ValueError('留出题必须为对象')
    try:
        ctx = ContextItem.model_validate(dict(data, id='', entry_id=''), strict=True)
    except ValueError as exc:
        raise ValueError('留出题字段格式错误') from exc
    if (not ctx.sentence.replace('___', '').strip() or not ctx.blank_answers
            or not all(a.strip() and '___' not in a for a in ctx.blank_answers)
            or ctx.sentence.count('___') != len(ctx.blank_answers)
            or ctx.target_form != ' ... '.join(ctx.blank_answers) or not (ctx.translation_zh.strip() or ctx.translation_en.strip())
            or not 0 <= ctx.inflection_tier <= 2 or not 1 <= ctx.difficulty <= 5):
        raise ValueError('留出题需要独立题干、匹配的答案和译文')


def install(conn, book_id, uid, data):
    # Private per-membership metadata, outside the fields hydrated by catalog.enrich.
    # Existing profile backups already include this payload and the shown events.
    payload = json.loads(conn.execute('SELECT payload FROM sense_index WHERE sense_uid=?', (uid,)).fetchone()[0])
    if data is not None:
        validate(data)
        usages.for_context(payload, data)
    saved = payload.setdefault('_holdouts', {})
    if saved.get(book_id) == data:
        return False
    if previous := saved.get(book_id):
        cid = _id(book_id, previous)
        if conn.execute('SELECT 1 FROM review_logs WHERE context_id=? LIMIT 1', (cid,)).fetchone():
            # Keep archived data by historical ID, never as an exportable test.
            conn.execute('INSERT OR IGNORE INTO context_meta VALUES(?,?)',
                         (cid, json.dumps({'_archived_holdout': previous}, ensure_ascii=False)))
    if data is None:
        saved.pop(book_id, None)
    else:
        saved[book_id] = data
    conn.execute('UPDATE sense_index SET payload=? WHERE sense_uid=?',
                 (json.dumps(payload, ensure_ascii=False), uid))
    return True


def attach_for_export(conn, book_id, entries):
    by_uid = {e['sense_uid']: e for e in entries}
    for uid, raw in conn.execute('''SELECT sense_uid,payload FROM sense_index
            WHERE sense_uid IN (SELECT value FROM json_each(?)) AND json_type(payload,'$._holdouts')='object' ''',
            (json.dumps(list(by_uid)),)):
        data = json.loads(raw)['_holdouts'].get(book_id)
        if data:
            by_uid[uid]['holdout'] = data


def mastered_due(card, now):
    if card.card_type != 'concept_recall' or card.lifecycle_state != 'active':
        return False
    last = parse_utc(card.fsrs_state.get('last_review'))
    due = parse_utc(card.due_at)
    return bool(last and due and due <= now and due - last >= timedelta(days=MASTERY_DAYS))


def _id(book, data):
    return PREFIX + hashlib.sha256(json.dumps([book, data], sort_keys=True).encode()).hexdigest()


def available(conn, source, entry_id, cid):
    rows = conn.execute(f'''SELECT m.book_id,s.payload FROM sense_index s
        JOIN book_entries m USING(entry_source,entry_id) JOIN books b ON b.id=m.book_id
        WHERE s.entry_source=? AND s.entry_id=? AND {ENABLED} AND b.study_mode='recall' ''', (source, entry_id))
    return any(cid == _id(book, data) for book, raw in rows if (data := json.loads(raw).get('_holdouts', {}).get(book)))


def lookup(db, card, entry, *, resume_id=None):
    """Select only from enabled book memberships. A shown item can only resume its turn."""
    if entry is None:
        return None
    with db._connect_user() as conn:
        if resume_id:
            if not conn.execute('''SELECT 1 FROM study_turns WHERE card_id=?
                    AND json_extract(payload,'$.context_id')=?''', (card.card_id, resume_id)).fetchone():
                return None
        elif conn.execute('''SELECT 1 FROM study_events WHERE card_id=? AND kind='shown'
                AND json_extract(payload,'$.holdout')=1 LIMIT 1''', (card.card_id,)).fetchone():
            return None
        rows = conn.execute(f'''SELECT m.book_id, s.payload FROM sense_index s
            JOIN book_entries m USING(entry_source,entry_id) JOIN books b ON b.id=m.book_id
            WHERE s.sense_uid=? AND {ENABLED} AND b.study_mode='recall' ORDER BY m.rowid''', (entry.sense_uid,))
        for book, raw in rows:
            data = json.loads(raw).get('_holdouts', {}).get(book)
            if not data:
                continue
            cid = _id(book, data)
            if resume_id and cid != resume_id:
                continue
            # Old versions, disabled books and personal additions can also have
            # exposed this prompt. Retired examples are kept for this comparison.
            gap, full = keys(data)
            if any(gap == a or full == b for a,b in (keys(c.model_dump()) for c in entry.contexts)):
                continue
            history = conn.execute('''SELECT * FROM custom_contexts WHERE entry_source=? AND entry_id=?''',
                                   (entry.entry_source, entry.id))
            if any(gap == a or full == b for a,b in (
                    keys(db._row_to_context(row, entry.entry_source).model_dump()) for row in history)):
                continue
            return ContextItem(**data, id=cid, entry_source=entry.entry_source, entry_id=entry.id)
    return None
