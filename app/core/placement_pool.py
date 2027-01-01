"""Placement reads installed recall material, not the current daily study scope."""
from __future__ import annotations

import random
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from app.core import catalog, holdouts, usages
from app.core.books import LEVELS
from app.core.scheduler import MASTERY_DAYS, parse_utc


# A disabled book is still installed. Never use a disconnected, retired or
# recognition-only example, even when it happens to share a concept card.
_MEMBERS = '''FROM cards c JOIN book_entries m USING(entry_source,entry_id)
    JOIN books b ON b.id=m.book_id AND b.lang=c.lang
    WHERE c.card_type='concept_recall' AND c.lifecycle_state!='suspended'
      AND b.study_mode='recall' AND b.uninstalled=0'''

_ORDINARY = """x.id NOT LIKE 'holdout:%' AND trim(x.target_form)!=''
    AND instr(x.sentence,'___')>0 AND trim(replace(x.sentence,'___',''))!=''
    AND x.inflection_tier<=c.unlocked_tier
    AND NOT coalesce(json_extract(n.payload,'$._retired'),0)"""


def _rows(db, lang, book_id='', *, verify=False, book_ids=None):
    """One indexed existence check per membership; hydrate only actual prompts."""
    selected = list(dict.fromkeys(b for b in (book_ids or ()) if b))
    params = dict(lang=lang, book=book_id)
    if selected:
        placeholders = ','.join(f':bid{i}' for i in range(len(selected)))
        book_filter = f'AND b.id IN ({placeholders})'
        params.update({f'bid{i}': bid for i, bid in enumerate(selected)})
    else:
        book_filter = "AND (:book='' OR b.id=:book)"
    with db._connect_user() as conn:
        catalog._attach(db, conn)
        reservations = 'JOIN' if verify else 'LEFT JOIN'
        rows = conn.execute(f'''SELECT c.card_id,c.lifecycle_state,c.updated_at,c.due_at,
                json_extract(c.fsrs_state_json,'$.last_review') AS last_review,
                p.due_at AS pending, json_extract(p.payload,'$.book_id') AS pending_book,
                b.id AS book_id,b.title,s.sense_uid,
                coalesce(nullif(e.cefr_level,''),nullif(l.cefr_level,''),m.level) AS level,
                coalesce(e.pos,l.pos) AS pos,coalesce(e.frequency_rank,l.frequency_rank) AS frequency
            FROM cards c JOIN book_entries m USING(entry_source,entry_id)
            JOIN books b ON b.id=m.book_id AND b.lang=c.lang
            JOIN sense_index s USING(entry_source,entry_id)
            LEFT JOIN custom_entries e ON c.entry_source='custom' AND e.id=c.entry_id AND e.lang=c.lang
            LEFT JOIN lex.entries l ON c.entry_source='seed' AND l.id=c.entry_id AND l.lang=c.lang
            {reservations} placement_pending p ON p.card_id=c.card_id
            WHERE c.lang=:lang AND c.card_type='concept_recall' AND c.lifecycle_state!='suspended'
              AND b.study_mode='recall' AND b.uninstalled=0 {book_filter}
              AND (e.id IS NOT NULL OR l.id IS NOT NULL)
              AND (EXISTS (SELECT 1 FROM custom_contexts x
                    LEFT JOIN book_contexts bc ON bc.context_id=x.id
                    LEFT JOIN context_meta n ON n.context_id=x.id
                    WHERE x.entry_source=c.entry_source AND x.entry_id=c.entry_id
                      AND (bc.book_id=b.id OR (bc.book_id IS NULL AND json_extract(n.payload,'$.owner_book') IS NULL))
                      AND {_ORDINARY})
                OR (l.id IS NOT NULL AND EXISTS (SELECT 1 FROM lex.contexts x
                    LEFT JOIN context_meta n ON n.context_id=x.id
                    WHERE x.entry_id=l.id AND {_ORDINARY})))
            ORDER BY b.rowid''', params)
        for row in rows:
            yield row


def _category(row, now):
    if row['pending']:
        return 'verify' if parse_utc(row['pending']) <= now else 'pending'
    if row['lifecycle_state'] == 'new':
        return 'new'
    if row['lifecycle_state'] == 'active':
        due = parse_utc(row['due_at'])
        if not due or due <= now:
            return 'due'
        last = parse_utc(row['last_review'])
        if last and due - last >= timedelta(days=MASTERY_DAYS):
            return 'long'
    return 'other'


def inventory(db, lang):
    now = datetime.now(timezone.utc)
    counts = dict(new_count=0, due_count=0, long_count=0, verify_count=0)
    levels, books, seen = set(), {}, set()
    for row in _rows(db, lang):
        books[row['book_id']] = dict(id=row['book_id'], title=row['title'])
        levels.add(db._level(row['level']))
        if row['sense_uid'] in seen:
            continue
        seen.add(row['sense_uid'])
        key = _category(row, now) + '_count'
        if key in counts:
            counts[key] += 1
    return dict(levels=[v for v in LEVELS if v != '?' and v in levels], books=list(books.values()), **counts)


def _balanced(rows):
    """Round-robin shuffled POS/frequency strata within each level, without replacement."""
    buckets = defaultdict(list)
    for item, pos, rank in rows:
        band = 0 if not rank else 1 if rank <= 1000 else 2 if rank <= 5000 else 3
        buckets[item['level'], pos, band].append(item)
    groups = list(buckets.values())
    for group in groups:
        random.shuffle(group)
    result = []
    while groups:
        random.shuffle(groups)
        result.extend(group.pop() for group in groups)
        groups = [group for group in groups if group]
    return result


def pool(db, lang, mode, level='', book_id='', *, book_ids=None):
    wanted = {'placement': None, 'screening': 'new', 'recheck': 'long', 'verify': 'verify'}
    if mode not in wanted:
        raise ValueError('未知的测试模式')
    now = datetime.now(timezone.utc)
    selected = {}
    for row in _rows(db, lang, book_id, verify=mode == 'verify', book_ids=book_ids):
        # Prefer the reserved membership but allow another installed recall
        # source to take over if that membership or its material disappeared.
        if row['sense_uid'] in selected and row['book_id'] != row['pending_book']:
            continue
        band = db._level(row['level'])
        if mode == 'placement':
            if row['pending'] or band == '?':
                continue  # level is the ladder's starting point, not a filter
        elif (level and band != level) or _category(row, now) != wanted[mode]:
            continue
        item = dict(card_id=row['card_id'], level=band, book_id=row['book_id'], updated_at=row['updated_at'])
        selected[row['sense_uid']] = (item, row['pos'], row['frequency'])
    # A second batch should advance through the book, not immediately draw
    # the same unknown new words or the same intact long memories again.
    ordered = _balanced(selected.values())
    if mode in ('screening', 'recheck'):
        with db._connect_user() as conn:
            last = dict(conn.execute('''SELECT i.card_id,max(i.rowid) FROM placement_items i
                JOIN placement_runs r ON r.id=i.run_id WHERE r.lang=? AND r.mode=?
                AND NOT json_extract(i.payload,'$.dispute') GROUP BY i.card_id''', (lang,mode)))
        ordered.sort(key=lambda item: last.get(item['card_id'], 0))
    return ordered


def _material(db, conn, card, book_id=''):
    if not card or card.card_type != 'concept_recall' or card.lifecycle_state == 'suspended':
        return None
    owners = {r[0] for r in conn.execute('SELECT b.id ' + _MEMBERS + ''' AND c.card_id=? AND c.lang=?
            AND c.entry_source=? AND c.entry_id=? AND (?='' OR b.id=?)''',
            (card.card_id, card.lang, card.entry_source, card.entry_id, book_id, book_id))}
    if not owners:
        return None
    entry = db.get_entry(card.entry_source, card.entry_id)
    if not entry or entry.lang != card.lang:
        return None
    scoped = dict(conn.execute('''SELECT x.id,bc.book_id FROM custom_contexts x
        LEFT JOIN book_contexts bc ON bc.context_id=x.id LEFT JOIN context_meta n ON n.context_id=x.id
        WHERE x.entry_source=? AND x.entry_id=? AND (bc.book_id IS NOT NULL
          OR json_extract(n.payload,'$.owner_book') IS NOT NULL)''', (card.entry_source, card.entry_id)))
    ordinary = []
    for x in entry.contexts:
        if x.id in scoped and scoped[x.id] not in owners:
            continue
        if x.id.startswith(holdouts.PREFIX) or not x.target_form.strip() or not x.sentence.replace('___', '').strip():
            continue
        answers = x.blank_answers or [x.target_form]
        if x.sentence.count('___') == len(answers) and all(a.strip() for a in answers):
            ordinary.append(x if x.blank_answers else x.model_copy(update={'blank_answers': answers}))
    entry.contexts = ordinary
    return entry if entry.contexts else None


def pick(db, card, book_id='', previous=None, context_id=''):
    """Resume exactly, or prefer a different unlocked reading and the least recently shown sentence."""
    with db._connect_user() as conn:
        entry = _material(db, conn, card, book_id)
        if not entry:
            return None
        choices = [x for x in entry.contexts if x.inflection_tier <= card.unlocked_tier]
        if context_id:
            choice = next((x for x in choices if x.id == context_id), None)
            return (usages.for_context(entry, choice), choice) if choice else None
        if not choices:
            return None
        prior = previous or {}
        avoid = prior.get('context_id') or card.last_context_id
        sentence = prior.get('sentence') or next((x.sentence for x in entry.contexts if x.id == avoid), '')
        others = [x for x in choices if x.id != avoid and x.sentence != sentence]
        alternate = [x for x in others if prior.get('usage_id') and x.usage_id != prior['usage_id']]
        choices = alternate or others or choices
        shown = dict(conn.execute('''SELECT context,max(at) FROM (
            SELECT json_extract(payload,'$.context') AS context,occurred AS at FROM study_events
                WHERE card_id=? AND kind='shown'
            UNION ALL SELECT json_extract(payload,'$.context_id'),json_extract(payload,'$.shown_at')
                FROM placement_items WHERE card_id=?) GROUP BY context''', (card.card_id,card.card_id)))
        oldest = min(shown.get(x.id) or '' for x in choices)
        choice = random.choice([x for x in choices if (shown.get(x.id) or '') == oldest])
        return usages.for_context(entry, choice), choice


def _gap_id(lang):
    return f'placement_gaps_{lang}'


def _example_key(x):
    return x.sentence, tuple(x.blank_answers), x.usage_id, x.subgroup_id, x.inflection_tier


def collect(db, lang, card_ids):
    """Share progress but give book-owned examples independent IDs and scope."""
    book_id = _gap_id(lang)
    with db.study_transaction() as conn, db.relations.preserving_clean(conn):
        target = conn.execute('SELECT * FROM books WHERE id=?', (book_id,)).fetchone()
        if not target:
            titles = {row[0] for row in conn.execute('SELECT title FROM books WHERE lang=?', (lang,))}
            title, i = '过筛补漏', 1
            while title in titles:
                i += 1
                title = f'过筛补漏（{i}）'
            conn.execute("INSERT INTO books(id,lang,title,kind) VALUES(?,?,?,'custom')", (book_id, lang, title))
        elif (target['lang'] != lang or target['uninstalled'] or target['kind'] != 'custom'
              or target['study_mode'] != 'recall'):
            raise ValueError('补漏词本不可用')
        elif not target['enabled'] or target['level']:
            conn.execute("UPDATE books SET enabled=1,level='' WHERE id=?", (book_id,))
        touched = []
        for cid in dict.fromkeys(card_ids):
            card = db.get_card(cid)
            entry = _material(db, conn, card) if card and card.lang == lang else None
            if not entry:
                raise ValueError('补漏词卡已不可用')
            db.link_entry(conn, book_id, card.entry_source, card.entry_id, entry.cefr_level)
            # Global examples already work in every book. A scoped context_id can
            # have only one owner, so never reassign the original book's row.
            owned = {r[0] for r in conn.execute('''SELECT context_id FROM book_contexts
                 WHERE entry_source=? AND entry_id=? AND book_id!=?''', (card.entry_source, card.entry_id, book_id))}
            available = {_example_key(x) for x in entry.contexts if x.id not in owned}
            approved = db._get_whitelist_map(conn, list(owned))
            for x in entry.contexts:
                if _example_key(x) in available:
                    continue
                data = x.model_dump(exclude={'id'})
                if x.id in approved:
                    # get_entry merges personal approvals for grading only. Keep
                    # these out of portable book synonyms when cloning the slot.
                    data['valid_synonyms'] = [s for s in x.valid_synonyms if s not in approved[x.id]]
                copy = db.add_extra_context(card.entry_source, card.entry_id, data,
                                            book_id=book_id, connection=conn)
                for answer in approved.get(x.id, ()):
                    db.add_synonym_whitelist(copy.id, answer)
                available.add(_example_key(x))
            touched.append(entry.sense_uid)
        if touched:
            db.relations.refresh(conn, touched)
    return book_id


def disable_options(db, lang, levels, *, book_ids=None):
    """Check the entire book, never just the subset matching its current level filter."""
    selected = set(b for b in (book_ids or ()) if b)
    with db._connect_user() as conn:
        catalog._attach(db, conn)
        rows = conn.execute('''SELECT b.id,b.title,min(m.level) AS level FROM books b
            JOIN book_entries m ON m.book_id=b.id
            LEFT JOIN custom_entries e ON m.entry_source='custom' AND e.id=m.entry_id AND e.lang=b.lang
            LEFT JOIN lex.entries l ON m.entry_source='seed' AND l.id=m.entry_id AND l.lang=b.lang
            WHERE b.lang=? AND b.enabled=1 AND b.uninstalled=0
              AND b.study_mode='recall' AND b.kind!='personal' AND b.id!=?
            GROUP BY b.id HAVING count(DISTINCT m.level)=1
              AND min(coalesce(upper(trim(coalesce(e.cefr_level,l.cefr_level)))=m.level,0))=1
            ORDER BY b.rowid''', (lang, _gap_id(lang)))
        return [dict(id=r['id'], title=r['title']) for r in rows
                if r['level'] in levels and r['level'] != '?' and (not selected or r['id'] in selected)]
