"""Books select senses; only the cards table owns FSRS state."""
from __future__ import annotations

import json
import random
import uuid
from collections import defaultdict

LEVELS = ('A1', 'A2', 'B1', 'B2', 'C1', 'C2', '?')


def _book_origin(conn, book, official):
    from app.core.wordbook_catalog import source_uids
    if book['kind'] == 'personal':
        return 'personal'
    if book['kind'] != 'custom' or book['id'] == f"placement_gaps_{book['lang']}":
        return 'system'
    uid = book['portable_uid']
    if not uid:
        sources = source_uids(conn, book['id'])
        if not sources:
            return 'custom'
        if len(sources) > 1:
            return 'mixed'
        uid = next(iter(sources))
    return 'official' if uid in official else 'external'


# An empty level filter includes ungraded entries too. Use EXISTS, not a join:
# membership in two enabled books must not double the number of scheduled cards.
ENABLED = """b.enabled=1 AND b.uninstalled=0 AND (b.level='' OR b.level=m.level)"""
MODE_MATCH = """b.study_mode=CASE WHEN c.card_type='recognition' THEN 'recognition' ELSE 'recall' END"""
IN_SCOPE = f"""EXISTS (SELECT 1 FROM book_entries m JOIN books b ON b.id=m.book_id
    WHERE m.entry_source=c.entry_source AND m.entry_id=c.entry_id AND b.lang=c.lang AND {ENABLED} AND {MODE_MATCH})"""

# Direct-to-quiz imports are active, but their initial due time is just the insertion time.
DIRECT = "(c.card_type='concept_recall' AND c.reps=0 AND c.encoded_at IS NULL AND c.due_at IS c.created_at)"


def _mixed_window(rows, today):
    """Shuffle each round of books, then sample within the chosen book.

    The remaining count is a countdown: each draw moves back one position in
    the same permutation until the round ends. No cursor to advance on refresh
    or audio lookahead. Book/card UUIDs differ between independent imports.
    """
    pools = defaultdict(list)
    for cid, book in rows:
        pools[book].append(cid)
    if not pools:
        return []
    books = sorted(pools)
    cycle, position = divmod(len(rows) - 1, len(books))
    rng = random.Random(f'{today}:{books}:{cycle}')
    rng.shuffle(books)
    first = books.pop(position)
    # Keep backup candidates from other books for lemma and synonym spacing.
    ids = []
    for book in [first, *books]:
        pool = pools[book]
        draw = random.Random(f'{today}:{pool[0]}:{len(pool)}')
        ids.extend(draw.sample(pool, min(len(pool), 32)))
        if len(ids) >= 64:
            break
    return ids


class BookStore:
    def init_books(self, conn=None):
        from app.plugins.registry import registry
        if conn is None:
            return self.init_all()
        for plugin in registry.list_plugins():
            lang = plugin['code']
            conn.execute("INSERT OR IGNORE INTO books(id,lang,title,kind) VALUES (?,?,?,'personal')",
                         (f'personal_{lang}', lang, '个人词本'))
        # Don't remove memberships or cascade-delete examples if a seed is retired.
        retired = {row[0] for row in conn.execute("SELECT lang FROM books WHERE kind='seed' AND uninstalled=1")}
        seeds = [(f"seed_{r['lang']}", r['id'], self._level(r['cefr_level']))
                 for r in conn.execute('SELECT id,lang,cefr_level FROM seed.entries')
                 if registry.has(r['lang']) and r['lang'] not in retired]
        for lang in sorted({book_id.removeprefix('seed_') for book_id, _, _ in seeds}):
            conn.execute("INSERT OR IGNORE INTO books(id,lang,title,kind) VALUES (?,?,?,'seed')",
                         (f'seed_{lang}', lang, '内置基础词'))
        conn.executemany("""INSERT INTO book_entries VALUES (?,'seed',?,?)
            ON CONFLICT DO UPDATE SET level=excluded.level WHERE level!=excluded.level""", seeds)
        if not conn.execute("SELECT 1 FROM schema_meta WHERE key='books_initialized'").fetchone():
            conn.executemany("INSERT OR IGNORE INTO book_entries VALUES (?,'custom',?,?)",
                ((f"personal_{r['lang']}", r['id'], self._level(r['cefr_level']))
                 for r in conn.execute('SELECT id,lang,cefr_level FROM custom_entries') if registry.has(r['lang'])))
            conn.execute("INSERT INTO schema_meta VALUES('books_initialized','1')")
        self.migrate_book_identities(conn)

    @staticmethod
    def migrate_book_identities(conn):
        """Conservatively bind portable_uid on legacy single-source custom books only."""
        conn.execute("UPDATE books SET portable_uid=NULL WHERE kind='personal' AND portable_uid IS NOT NULL")
        rows = conn.execute(
            "SELECT id, lang FROM books WHERE kind='custom' AND uninstalled=0 AND portable_uid IS NULL"
        ).fetchall()
        for row in rows:
            book_id, lang = row['id'], row['lang']
            uids = set()
            meta_row = conn.execute('SELECT payload FROM book_meta WHERE book_id=?', (book_id,)).fetchone()
            if meta_row and meta_row[0]:
                course_uid = json.loads(meta_row[0]).get('course_source_uid')
                if isinstance(course_uid, str) and course_uid.strip():
                    uids.add(course_uid.strip())
            for (batch_uid,) in conn.execute(
                """SELECT DISTINCT json_extract(payload,'$.metadata.book_uid')
                   FROM import_batches WHERE json_extract(payload,'$.book_id')=?""",
                (book_id,),
            ):
                if isinstance(batch_uid, str) and batch_uid.strip():
                    uids.add(batch_uid.strip())
            if len(uids) != 1:
                continue
            uid = next(iter(uids))
            if conn.execute(
                'SELECT 1 FROM books WHERE lang=? AND portable_uid=? AND id!=?',
                (lang, uid, book_id),
            ).fetchone():
                continue
            conn.execute(
                'UPDATE books SET portable_uid=? WHERE id=? AND portable_uid IS NULL',
                (uid, book_id),
            )

    @staticmethod
    def _level(value):
        value = value.strip().upper()
        return value if value in LEVELS else '?'

    def book_catalog(self, lang):
        from app.core.wordbook_catalog import catalog_by_uid
        official = catalog_by_uid()
        with self._connect_user() as conn:
            rows = conn.execute('''SELECT b.*, count(m.entry_id) AS total,
                    count(CASE WHEN b.level='' OR b.level=m.level THEN m.entry_id END) AS selected,
                    count(CASE WHEN (b.level='' OR b.level=m.level) AND c.lang=b.lang
                        AND c.lifecycle_state!='suspended' THEN 1 END) AS playable,
                    count(CASE WHEN c.reps>0 THEN 1 END) AS studied
                FROM books b LEFT JOIN book_entries m ON b.id=m.book_id
                LEFT JOIN cards c ON c.entry_source=m.entry_source AND c.entry_id=m.entry_id
                    AND c.card_type=CASE b.study_mode WHEN 'recognition' THEN 'recognition' ELSE 'concept_recall' END
                WHERE b.lang=? AND b.uninstalled=0 GROUP BY b.id ORDER BY b.rowid''', (lang,))
            books = [dict(row) for row in rows]
            for book in books:
                book['origin'] = _book_origin(conn, book, official)
                book['can_capture'] = book['origin'] in ('personal', 'custom')
        return {'books': books, 'sample': None}

    @staticmethod
    def target_book(conn, lang, book_id=None, *, capture=False):
        target = book_id or f'personal_{lang}'
        book = conn.execute("SELECT * FROM books WHERE id=? AND lang=? AND uninstalled=0 AND kind IN ('personal','custom')",
                            (target, lang)).fetchone()
        if not book:
            raise ValueError('请选择当前语种的个人词本或自建词书')
        if capture and _book_origin(conn, book, ()) not in ('personal', 'custom'):
            raise ValueError('这本词书不接受新增词条，请选择个人词本或自建词书')
        return target

    @staticmethod
    def book_mode(conn, book_id):
        return conn.execute('SELECT study_mode FROM books WHERE id=?', (book_id,)).fetchone()[0]

    def ensure_book_card(self, conn, book_id, source, entry_id, lang, *, playable, skip_stage0=False):
        if not playable:
            return None
        recognition = self.book_mode(conn, book_id) == 'recognition'
        return self.ensure_card(source, entry_id, lang, 'recognition' if recognition else 'concept_recall',
                                'active' if skip_stage0 and not recognition else 'new', connection=conn)

    def link_entry(self, conn, book_id, source, entry_id, level=None):
        if level is None:
            row = conn.execute('SELECT level FROM book_entries WHERE entry_source=? AND entry_id=? LIMIT 1',
                               (source, entry_id)).fetchone()
            level = row[0] if row else ''
        added = conn.execute('INSERT OR IGNORE INTO book_entries VALUES(?,?,?,?)',
                             (book_id, source, entry_id, self._level(level))).rowcount
        if added:
            # Restore scoped examples only if the original membership returns.
            conn.execute('''INSERT OR IGNORE INTO book_contexts
                SELECT x.id,?,x.entry_source,x.entry_id FROM custom_contexts x JOIN context_meta n ON n.context_id=x.id
                WHERE x.entry_source=? AND x.entry_id=? AND json_extract(n.payload,'$.owner_book')=?''',
                (book_id, source, entry_id, book_id))
        return added

    @staticmethod
    def _retain_scope(conn, book_id, source=None, entry_id=None):
        # Membership deletion cascades to book_contexts, not the actual examples.
        # Never let that turn a private example into a global one or lose its notes.
        conn.execute('''INSERT INTO context_meta(context_id,payload)
            SELECT context_id,json_object('owner_book',book_id) FROM book_contexts
            WHERE book_id=? AND (? IS NULL OR (entry_source=? AND entry_id=?))
            ON CONFLICT(context_id) DO UPDATE SET payload=json_patch(context_meta.payload,excluded.payload)''',
            (book_id, source, source, entry_id))

    def set_membership(self, book_id, source, entry_id, include):
        with self.study_transaction() as conn, self.relations.preserving_clean(conn):
            entry = self.get_entry(source, entry_id)
            if not entry:
                raise ValueError('词条不存在')
            self.target_book(conn, entry.lang, book_id, capture=include)
            if include:
                mode = self.book_mode(conn, book_id)
                if mode == 'recognition' and not entry.gloss_zh.strip():
                    raise ValueError('认读词条缺少中文释义，请先补全再归册')
                self.link_entry(conn, book_id, source, entry_id, entry.cefr_level)
                from app.core import usages
                playable = entry.gloss_zh.strip() if mode == 'recognition' else usages.bridge_gloss(entry)
                self.ensure_book_card(conn, book_id, source, entry_id, entry.lang, playable=playable)
            else:
                self._retain_scope(conn, book_id, source, entry_id)
                conn.execute('DELETE FROM book_entries WHERE book_id=? AND entry_source=? AND entry_id=?',
                             (book_id, source, entry_id))
                self._end_removed_turns(conn, [entry.sense_uid])
            self.relations.refresh(conn,[entry.sense_uid])

    def save_book(self, lang, title, book_id=None, enabled=True, level='', study_mode=None):
        from app.core.exchange import study_mode as validate_mode
        if study_mode is not None:
            validate_mode(study_mode)
        title = title.strip()
        if not 1 <= len(title) <= 50 or level not in ('', *LEVELS):
            raise ValueError('请填写 1–50 字书名和有效的分级')
        with self._connect_user(write=True) as conn:
            if book_id:
                row = conn.execute('SELECT * FROM books WHERE id=? AND lang=?', (book_id, lang)).fetchone()
                if not row or row['uninstalled'] or (row['kind'] not in ('personal', 'custom') and title != row['title']):
                    raise ValueError('词书不存在或不允许改名')
                mode = study_mode or row['study_mode']
                if mode != row['study_mode'] and (row['kind'] != 'custom' or row['portable_uid'] or conn.execute(
                        'SELECT 1 FROM book_entries WHERE book_id=?', (book_id,)).fetchone()):
                    raise ValueError('有成员或已绑定来源的词书不能改学习模式')
                conn.execute('UPDATE books SET enabled=?,level=?,title=?,study_mode=? WHERE id=?', (enabled,level,title,mode,book_id))
            else:
                book_id = uuid.uuid4().hex
                conn.execute("INSERT INTO books(id,lang,title,kind,enabled,level,study_mode) VALUES(?,?,?,'custom',?,?,?)",
                             (book_id, lang, title, enabled, level, study_mode or 'recall'))
        return book_id

    def update_book_scope(self, lang, changes: dict[str, bool]):
        """Apply only the toggled switches; never overwrite unrelated shelf edits."""
        with self.study_transaction() as conn:
            result = conn.executemany('''UPDATE books SET enabled=?
                WHERE id=? AND lang=? AND uninstalled=0''',
                ((enabled, book_id, lang) for book_id, enabled in changes.items()))
            if result.rowcount != len(changes):
                raise ValueError('词书已移除或不属于当前语种，请重新打开训练范围')

    def delete_book(self, book_id):
        self.delete_books([book_id])

    def delete_books(self, book_ids, *, lang=None):
        """Retire one selection atomically, without deleting senses or cards."""
        ids = list(dict.fromkeys(book_ids))
        if not ids:
            raise ValueError('请先选择词书')
        with self.study_transaction() as conn, self.relations.preserving_clean(conn):
            rows = conn.execute("SELECT id,kind,lang,study_mode,uninstalled FROM books "
                                "WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(ids),)).fetchall()
            if len(rows) != len(ids) or any(
                row['kind'] not in ('custom', 'sample', 'seed') or (lang is not None and (row['lang'] != lang or row['uninstalled']))
                for row in rows
            ):
                raise ValueError('仅允许移除当前语种的非个人词书，请刷新书架后重试')
            touched = set()
            for row in rows:
                if row['uninstalled']:
                    continue
                book_id = row['id']
                touched.update(r[0] for r in conn.execute('''SELECT sense_uid FROM book_entries
                    JOIN sense_index USING(entry_source,entry_id) WHERE book_id=?''', (book_id,)))
                self._retain_scope(conn, book_id)
                if row['kind'] == 'seed' or row['study_mode'] == 'recognition':
                    conn.execute('UPDATE books SET enabled=0,uninstalled=1 WHERE id=?', (book_id,))
                    conn.execute('DELETE FROM book_entries WHERE book_id=?', (book_id,))
                    if row['kind'] == 'seed':
                        self.relations.unlink_book(book_id, conn=conn)
                else:
                    conn.execute('DELETE FROM books WHERE id=?', (book_id,))
                    self.relations.unlink_book(book_id, conn=conn)
            self._end_removed_turns(conn, touched)
            self.relations.refresh(conn, touched)

    def _end_removed_turns(self, conn, senses):
        from app.core.training import turn_source_available

        turns = conn.execute(f'''SELECT c.*, t.payload AS turn, {IN_SCOPE} AS in_scope FROM study_turns t
            JOIN cards c USING(card_id) JOIN sense_index s USING(entry_source,entry_id)
            WHERE s.sense_uid IN (SELECT value FROM json_each(?))''', (json.dumps(list(senses)),)).fetchall()
        conn.executemany('DELETE FROM study_turns WHERE card_id=?',
                         ((r['card_id'],) for r in turns if not turn_source_available(self, r, conn=conn)))

    def edit_personal(self, entry_id, patch, translations):
        """Keep the gloss and its translations in one revision, never edit a course by alias."""
        with self.study_transaction() as conn:
            entry = self.get_entry('custom', entry_id)
            if not entry or entry.provenance.get('book_uid') or entry.extra_fields.get('usages'):
                raise ValueError('教材或分义词条不能在个人词本中直接改写')
            owners = conn.execute("SELECT book_id FROM book_entries WHERE entry_source='custom' AND entry_id=?",
                                  (entry_id,)).fetchall()
            if [r[0] for r in owners] != [f'personal_{entry.lang}']:
                raise ValueError('只可修改个人词本独有的词条')
            if patch:
                if patch.keys() - {'ipa', 'gloss_zh', 'gloss_l2'} or ('gloss_zh' in patch and not patch['gloss_zh'].strip()):
                    raise ValueError('请填写有效释义')
                self.revise_entry(entry_id, patch)
            own = {row[0] for row in conn.execute('''SELECT x.id FROM custom_contexts x
                LEFT JOIN book_contexts b ON b.context_id=x.id
                LEFT JOIN context_meta n ON n.context_id=x.id
                WHERE x.entry_source='custom' AND x.entry_id=? AND trim(x.sentence)!='___'
                  AND coalesce(b.book_id,json_extract(n.payload,'$.owner_book'),?)=?''',
                (entry_id, owners[0][0], owners[0][0]))}
            for context_id, text in translations.items():
                if context_id not in own:
                    raise ValueError('例句不属于此词条')
                self.revise_context(context_id, {'translation_zh': text})
            if patch and not self.get_card_by_entry('custom', entry_id, 'concept_recall'):
                self.ensure_book_card(conn, owners[0][0], 'custom', entry_id, entry.lang, playable=True)
            return self.get_entry('custom', entry_id)

    def capture_entry(self, payload, book_id, skip_stage0):
        """Single capture follows the same sense rules as batch import."""
        from app.core import catalog
        from app.core.importer import _normalized
        lang = payload['lang']
        with self._connect_user(write=True) as conn:
            catalog._attach(self, conn)
            self.relations.attach(conn)
            conn.execute('BEGIN IMMEDIATE')
            with self.relations.preserving_clean(conn):
                target = self.target_book(conn,lang,book_id,capture=True)
                mode = self.book_mode(conn, target)
                key = _normalized(payload['headword'])
                matches = catalog._local(self, conn, lang, [key])[key]
                match = catalog._match(conn, payload, matches)
                if not match:
                    entry,card = self._create_book_entry(conn, target, payload, skip_stage0, allow_pending=False)
                    self.relations.refresh(conn,[entry.sense_uid])
                    return entry,card,False
                source,eid = match['entry_source'],match['id']
                catalog._merge(self, conn, target, match, payload, skip_stage0)
                self.relations.refresh(conn,[match['sense_uid']])
        return self.get_entry(source,eid),self.get_card_by_entry(source,eid,'recognition' if mode=='recognition' else 'concept_recall'),True

    def import_batch(self, raw_text, lang, book_id=None, skip_duplicates=True, skip_stage0=False):
        from app.core.catalog import commit
        result = commit(self, raw_text, lang, book_id, skip_duplicates=skip_duplicates, skip_stage0=skip_stage0)
        result.pop('_words')
        return result

    def attach_examples(self, conn, book_id, source, entry_id, contexts):
        """Keep additional examples on the same sense, scoped to their book."""
        added = 0
        for ctx in contexts:
            sentence = ctx['sentence'].strip()
            if sentence == '___' or conn.execute('''SELECT 1 FROM custom_contexts x
                    LEFT JOIN book_contexts bc ON bc.context_id=x.id WHERE x.entry_source=? AND x.entry_id=?
                    AND x.sentence=? AND x.target_form=? AND (bc.book_id IS NULL OR bc.book_id=?)''',
                    (source, entry_id, sentence, ctx['target_form'],book_id)).fetchone():
                continue
            if source == 'seed':
                with self._connect_seed() as seed:
                    if seed.execute('SELECT 1 FROM contexts WHERE entry_id=? AND sentence=? AND target_form=?',
                                    (entry_id,sentence,ctx['target_form'])).fetchone():
                        continue
            self.add_extra_context(source,entry_id,ctx,book_id=book_id,connection=conn)
            added += 1
        return added

    def study_entry(self, source, entry_id, mode='recall'):
        entry = self.get_entry(source, entry_id)
        if not entry:
            return None
        with self._connect_user() as conn:
            scopes = {r[0]:r[1] for r in conn.execute(f'''SELECT x.id, ({ENABLED} AND b.study_mode=?)
                FROM custom_contexts x LEFT JOIN book_contexts bc ON bc.context_id=x.id
                LEFT JOIN context_meta n ON n.context_id=x.id
                LEFT JOIN book_entries m ON m.book_id=bc.book_id AND m.entry_source=x.entry_source AND m.entry_id=x.entry_id
                LEFT JOIN books b ON b.id=m.book_id WHERE x.entry_source=? AND x.entry_id=?
                AND (bc.book_id IS NOT NULL OR json_extract(n.payload,'$.owner_book') IS NOT NULL)''', (mode,source,entry_id))}
        if mode == 'recognition':
            unique = {}
            for ctx in sorted(entry.contexts, key=lambda c: (c.sentence.casefold(), c.translation_zh, c.id)):
                if scopes.get(ctx.id):
                    unique.setdefault(' '.join(ctx.sentence.casefold().split()), ctx)
            entry.contexts = list(unique.values())[:2]
            return entry
        selected = [ctx for ctx in entry.contexts if scopes.get(ctx.id, True)]
        if not selected:
            # No enabled example: retain a playable cloze without leaking a different book's sentence.
            from app.core.models import ContextItem
            selected = [ContextItem(id=f'bare:{source}:{entry_id}', entry_id=entry_id, entry_source=source,
                                    sentence='___', target_form=entry.headword, blank_answers=[entry.headword])]
        entry.contexts = [ctx for ctx in selected if ctx.sentence != '___'] or selected
        return entry

    @staticmethod
    def study_context_available(conn, source, entry_id, context_id):
        notes = conn.execute('SELECT payload FROM context_meta WHERE context_id=?', (context_id,)).fetchone()
        if notes and json.loads(notes[0]).get('_retired'):
            return False
        saved = conn.execute('''SELECT b.book_id FROM custom_contexts x LEFT JOIN book_contexts b ON b.context_id=x.id
            WHERE x.id=? AND x.entry_source=? AND x.entry_id=?''', (context_id, source, entry_id)).fetchone()
        if saved is None:
            return source == 'seed'  # Seed rows have no custom book owner.
        if not saved[0]:
            return not notes or not json.loads(notes[0]).get('owner_book')
        return bool(conn.execute(f'''SELECT 1 FROM book_entries m JOIN books b ON b.id=m.book_id
            WHERE m.book_id=? AND m.entry_source=? AND m.entry_id=? AND {ENABLED} AND b.study_mode='recall' ''',
            (saved[0], source, entry_id)).fetchone())

    def library_page(self, lang=None, search='', include_suspended=True, book_id='', level='',
                     offset=0, limit=50, study_only=False, *, for_export=False, lemma_uid='', sense_uid='',
                     installed_only=False, sense_uids=None):
        """Page the dictionary before hydrating contexts, memberships or FSRS JSON."""
        from app.core.catalog import _attach, enrich
        params = dict(lang=lang or '', book=book_id, level=level, q=search.strip().casefold(),
                      offset=offset, limit=limit)
        filters = ["(:lang='' OR e.lang=:lang)"]
        if sense_uid:
            params['sense'] = sense_uid
            filters.append('s.sense_uid=:sense')
        if sense_uids is not None:
            params['senses'] = json.dumps(list(sense_uids))
            filters.append('s.sense_uid IN (SELECT value FROM json_each(:senses))')
        if lemma_uid:
            params['lemma'] = lemma_uid
            filters.append('s.lemma_uid=:lemma')
        if params['q']:
            # English spelling fragments must not match prose. German uses English bridge glosses.
            params['zh'] = any('\u3400' <= ch <= '\u9fff' for ch in params['q'])
            filters.append("""(instr(fold(e.headword),:q)>0
                OR ((:zh OR e.lang!='en') AND instr(fold(coalesce(e.gloss_zh,'')),:q)>0)
                OR EXISTS (SELECT 1 FROM json_each(s.payload, '$.extra_fields.family_notes') n
                    WHERE n.type='object' AND (instr(fold(coalesce(json_extract(n.value,'$.word'),'')),:q)>0
                        OR ((:zh OR e.lang!='en') AND instr(fold(coalesce(json_extract(n.value,'$.meaning'),'')),:q)>0)))
                OR (e.lang!='en' AND (
                    instr(fold(coalesce(json_extract(s.payload,'$.extra_fields.gloss_en'),'')),:q)>0
                    OR instr(fold(coalesce(e.gloss_l2,'')),:q)>0
                    OR instr(fold(e.sense_key),:q)>0
                    OR EXISTS (SELECT 1 FROM json_each(s.payload,'$.extra_fields.usages') u
                        WHERE u.type='object' AND instr(fold(coalesce(json_extract(u.value,'$.gloss_en'),'')),:q)>0))))""")
        if level and book_id in ('','unfiled'):
            filters.append('cefr(e.cefr_level)=:level')
        if book_id:
            test = 'NOT EXISTS' if book_id == 'unfiled' else 'EXISTS'
            book_test = '' if book_id == 'unfiled' else ' AND m.book_id=:book'
            if level and book_id != 'unfiled':
                book_test += ' AND m.level=:level'
            filters.append(f'''{test} (SELECT 1 FROM book_entries m WHERE m.entry_source=s.entry_source
                            AND m.entry_id=e.id {book_test})''')
        if not include_suspended and not study_only:
            filters.append("c.lifecycle_state IS NOT 'suspended'")
        if installed_only:
            # A family includes all installed books, even outside today's study selection.
            filters.append('''EXISTS (SELECT 1 FROM book_entries m JOIN books b ON b.id=m.book_id
                WHERE m.entry_source=s.entry_source AND m.entry_id=e.id AND b.lang=e.lang AND b.uninstalled=0)''')
        if study_only:
            filters.append(f'''EXISTS (SELECT 1 FROM cards c WHERE c.entry_source=s.entry_source AND c.entry_id=e.id
                AND c.card_type IN ('concept_recall','recognition') AND {IN_SCOPE}
                {"AND c.lifecycle_state!='suspended'" if not include_suspended else ''})''')
        with self._connect_user() as conn:
            _attach(self,conn)
            conn.create_function('fold', 1, str.casefold)
            conn.create_function('cefr', 1, self._level)
            if not conn.in_transaction:
                conn.execute('BEGIN')
            # Prefer complete words across the entire filtered scope, before pagination.
            exact = '''fold(trim(e.headword))=:q OR EXISTS (
                SELECT 1 FROM json_each(s.payload, '$.extra_fields.family_notes') n
                WHERE n.type='object' AND fold(trim(coalesce(json_extract(n.value,'$.word'),'')))=:q
            )''' if params['q'] else '0'
            parts = []
            for src, table, ordering in [('seed','lex.entries','e.frequency_rank'),('custom','custom_entries','e.created_at')]:
                # Unglossed senses belong to books before they have a card.
                parts.append(f'''SELECT s.entry_source AS src,e.id,e.headword, {ordering} AS sort_key, ({exact}) AS exact_word
                    FROM {table} e JOIN sense_index s ON s.entry_source='{src}' AND s.entry_id=e.id
                    LEFT JOIN cards c ON c.entry_source=s.entry_source AND c.entry_id=e.id
                    AND c.card_type=CASE (SELECT study_mode FROM books WHERE id=:book)
                        WHEN 'recognition' THEN 'recognition' ELSE 'concept_recall' END WHERE {" AND ".join(filters)}''')
            query = ' UNION ALL '.join(parts)
            if params['q']:
                query = f'''WITH matches AS ({query}) SELECT * FROM matches
                    WHERE exact_word OR NOT EXISTS (SELECT 1 FROM matches WHERE exact_word)'''
            rows = conn.execute(f'''SELECT *,count(*) OVER () AS matched FROM ({query}) ORDER BY src DESC,
                CASE WHEN src='seed' THEN sort_key END IS NULL,
                CASE WHEN src='seed' THEN sort_key END,
                CASE WHEN src='custom' THEN sort_key END DESC, headword,id LIMIT :limit OFFSET :offset''', params).fetchall()
            if not rows:
                total = conn.execute(f'SELECT COUNT(*) FROM ({query})',params).fetchone()[0] if offset or not limit else 0
                return [],total
            total = rows[0]['matched']
            grouped = {(r['src'],r['id']):dict(cards=[],contexts=[],book_ids=[],book_levels={},scopes={}) for r in rows}
            for source in ('seed','custom'):
                ids = [i for s,i in grouped if s == source]
                if not ids:
                    continue
                args = (source,json.dumps(ids))
                table = 'lex.entries' if source == 'seed' else 'custom_entries'
                for r in conn.execute(f'SELECT * FROM {table} WHERE id IN (SELECT value FROM json_each(?))',(args[1],)):
                    grouped[source,r['id']]['record'] = r
                where = 'entry_source=? AND entry_id IN (SELECT value FROM json_each(?))'
                for r in conn.execute('SELECT * FROM sense_index WHERE '+where,args):
                    grouped[source,r['entry_id']]['index'] = r
                if not for_export:
                    for r in conn.execute('SELECT * FROM cards WHERE '+where,args):
                        grouped[source,r['entry_id']]['cards'].append(self._row_to_card(r).model_dump())
                for r in conn.execute('SELECT * FROM book_entries WHERE '+where,args):
                    grouped[source,r['entry_id']]['book_ids'].append(r['book_id'])
                    grouped[source,r['entry_id']]['book_levels'][r['book_id']] = r['level']
                for r in conn.execute('SELECT * FROM book_contexts WHERE '+where,args):
                    grouped[source,r['entry_id']]['scopes'][r['context_id']] = r['book_id']
                if source == 'seed':
                    for r in conn.execute('''SELECT * FROM lex.contexts WHERE entry_id IN (SELECT value FROM json_each(?))
                                            ORDER BY inflection_tier,difficulty,id''', (args[1],)):
                        grouped[source,r['entry_id']]['contexts'].append(self._row_to_context(r,source))
                for r in conn.execute('SELECT * FROM custom_contexts WHERE '+where+' ORDER BY inflection_tier,difficulty,created_at',args):
                    grouped[source,r['entry_id']]['contexts'].append(self._row_to_context(r,source))
            book_mode = self.book_mode(conn, book_id) if book_id not in ('', 'unfiled') and conn.execute(
                'SELECT 1 FROM books WHERE id=?', (book_id,)).fetchone() else None
            ids = [c.id for group in grouped.values() for c in group['contexts']]
            notes = {r[0]: json.loads(r[1]) for r in conn.execute(
                'SELECT context_id,payload FROM context_meta WHERE context_id IN (SELECT value FROM json_each(?))',
                (json.dumps(ids),))}
            wl = {} if for_export else self._get_whitelist_map(conn, ids)
            for row in rows:
                item = grouped[row['src'],row['id']]
                contexts = item.pop('contexts')
                for ctx in contexts:
                    owner = notes.get(ctx.id, {}).get('owner_book')
                    if owner:
                        item['scopes'].setdefault(ctx.id, owner)
                if not for_export:
                    item['archived_example_count'] = sum(bool(notes.get(c.id, {}).get('_retired')) or
                        (c.id in item['scopes'] and item['scopes'][c.id] not in item['book_ids']) for c in contexts)
                    if book_mode:
                        contexts = [c for c in contexts if item['scopes'].get(c.id,
                            book_id if book_mode == 'recall' else None) == book_id]
                    else:
                        contexts = [c for c in contexts if c.id not in item['scopes'] or
                                    item['scopes'][c.id] in item['book_ids']]
                self._merge_whitelist(contexts,wl)
                entry = self._row_to_entry(item.pop('record'),row['src'],contexts)
                item['entry'] = enrich(conn, entry, item.pop('index'), notes).model_dump()
            return list(grouped.values()), total

    def reading_progress(self, lang):
        """Count each playable concept once even with overlapping book selections."""
        with self._connect_user() as conn:
            rows = conn.execute(f'''WITH selected AS (SELECT b.id, b.rowid AS ord, b.title, b.level,
                    c.entry_source, c.entry_id, c.reps
                FROM books b JOIN book_entries m ON b.id=m.book_id
                JOIN cards c ON c.entry_source=m.entry_source AND c.entry_id=m.entry_id
                WHERE b.lang=? AND c.lang=b.lang AND {ENABLED}
                AND {MODE_MATCH} AND c.card_type!='form_drill' AND c.lifecycle_state!='suspended')
                SELECT title,level,(SELECT count(*) FROM (
                    SELECT DISTINCT entry_source,entry_id FROM selected WHERE reps>0))
                FROM selected GROUP BY id ORDER BY ord''', (lang,)).fetchall()
        return dict(books=[dict(title=r[0], level=r[1]) for r in rows], studied=rows[0][2] if rows else 0)

    def daily_answers(self, lang, start):
        """First committed answer establishes today's category, even after a lapse.

        Form drills and direct imports cost one slot even on their first answer.
        A preview's first test (even after midnight) stays separate from reviews.
        """
        with self._connect_user() as conn:
            rows = conn.execute('''SELECT r.card_id, r.card_type, c.encoded_at,
                    json_extract(r.prev_fsrs_state_json,'$.last_review') AS previous
                FROM review_logs r JOIN cards c USING(card_id)
                WHERE c.lang=? AND c.card_type!='recognition' AND r.reviewed_at>=? ORDER BY r.reviewed_at,r.rowid''', (lang, start))
            answered = set()
            reviews = total = 0
            for row in rows:
                total += 1
                if row['card_id'] in answered:
                    continue
                answered.add(row['card_id'])
                if row['card_type'] == 'form_drill' or row['previous'] or not row['encoded_at']:
                    reviews += 1
            return total, reviews, answered

    def queue_counts(self, lang, today, now, excluded, answered, *, learn_ahead_cutoff):
        with self._connect_user() as conn:
            return dict(conn.execute(f'''WITH scoped AS (
                SELECT *, lifecycle_state='active' AND buried_until IS NOT :today
                    AND card_id NOT IN (SELECT value FROM json_each(:excluded)) AS available,
                    card_id NOT IN (SELECT value FROM json_each(:answered)) AS fresh_slot,
                    (due_at IS NULL OR due_at<=:now) AS due
                FROM cards c WHERE lang=:lang AND c.card_type!='recognition' AND {IN_SCOPE}
                    AND NOT EXISTS (SELECT 1 FROM placement_pending p WHERE p.card_id=c.card_id))
                SELECT
                count(*) FILTER (WHERE lifecycle_state='suspended') AS suspended,
                count(*) FILTER (WHERE lifecycle_state='active') AS active_total,
                count(*) FILTER (WHERE lifecycle_state IN ('active','new') AND buried_until=:today) AS buried_today,
                count(*) FILTER (WHERE lifecycle_state='new' AND card_type='concept_recall'
                    AND buried_until IS NOT :today) AS new_total,
                count(*) FILTER (WHERE lifecycle_state='encoded_pending_first_test' AND buried_until IS NOT :today
                    AND card_id NOT IN (SELECT value FROM json_each(:excluded))) AS ready_stage0,
                count(*) FILTER (WHERE available AND due) AS due_reviews,
                count(*) FILTER (WHERE available AND NOT fresh_slot
                    AND (due_at IS NULL OR due_at<=:learn_ahead)) AS pending_corrections,
                count(*) FILTER (WHERE available AND due AND fresh_slot AND card_type='concept_recall') AS due_words,
                count(*) FILTER (WHERE available AND due AND fresh_slot AND card_type='form_drill') AS due_forms,
                count(*) FILTER (WHERE available AND NOT due AND fresh_slot AND card_type='concept_recall' AND reps>0) AS future_words
                FROM scoped''', dict(lang=lang, today=today, now=now.isoformat(),
                    learn_ahead=learn_ahead_cutoff.isoformat(),
                    answered=json.dumps(list(answered)), excluded=json.dumps(list(excluded)))).fetchone())

    def candidates(self, lang, state, today, excluded, *, cutoff=None, limit=None,
                   early_after=None, card_ids=None, scheduled_only=False):
        where = ['c.lang=?','c.lifecycle_state=?','c.buried_until IS NOT ?',"c.card_type!='recognition'",IN_SCOPE,
                 'NOT EXISTS (SELECT 1 FROM placement_pending p WHERE p.card_id=c.card_id)']
        params = [lang,state,today]
        if state == 'new':
            where.append("c.card_type='concept_recall'")
        if scheduled_only:
            where.append(f'NOT {DIRECT}')
        if cutoff:
            where.append('(c.due_at IS NULL OR c.due_at<=?)')
            params.append(cutoff.isoformat())
        if early_after is not None:
            where.append("c.card_type='concept_recall' AND c.reps>0 AND c.due_at>?")
            params.append(early_after.isoformat())
        if excluded:
            where.append('c.card_id NOT IN (SELECT value FROM json_each(?))')
            params.append(json.dumps(list(excluded)))
        if card_ids is not None:
            where.append('c.card_id IN (SELECT value FROM json_each(?))')
            params.append(json.dumps(list(card_ids)))
        order = 'encoded_at' if state == 'encoded_pending_first_test' else 'due_at'
        sql = f"SELECT c.* FROM cards c WHERE {' AND '.join(where)} ORDER BY {order},created_at,c.rowid LIMIT ?"
        with self._connect_user() as conn:
            for row in conn.execute(sql, (*params,limit if limit is not None else -1)):
                yield self._row_to_card(row)

    def next_unseen(self, lang, today, excluded, batch_size, *, projected_recent=(), direct_before=None):
        """Draw across enabled recall books; count a shared card only once."""
        direct = direct_before is not None
        eligible = f"c.lifecycle_state='active' AND {DIRECT} AND c.due_at<=:cutoff" if direct else "c.lifecycle_state='new'"
        with self._connect_user() as conn:
            rows = conn.execute(f'''SELECT c.card_id, min(m.book_id) FROM cards c
                JOIN book_entries m USING(entry_source,entry_id) JOIN books b ON b.id=m.book_id
                WHERE c.lang=:lang AND b.lang=c.lang AND {ENABLED} AND b.study_mode='recall'
                AND c.card_type='concept_recall' AND {eligible} AND c.buried_until IS NOT :today
                AND c.card_id NOT IN (SELECT value FROM json_each(:excluded))
                AND NOT EXISTS (SELECT 1 FROM placement_pending p WHERE p.card_id=c.card_id)
                GROUP BY c.rowid ORDER BY c.rowid''', dict(lang=lang,today=today,
                    excluded=json.dumps(list(excluded)),cutoff=direct_before.isoformat() if direct else None)).fetchall()
            cards = _mixed_window(rows, today)
            if not cards:
                return None
            recent = [r[0] for r in conn.execute('''SELECT card_id FROM study_events
                WHERE lang=? AND kind=? ORDER BY seq DESC LIMIT ?''',
                (lang, 'shown' if direct else 'encoded', max(3, batch_size)))]
            if projected_recent:
                # Read-only lookahead: newest projected encodings precede persisted ones.
                recent = [*reversed(projected_recent), *recent][:max(3, batch_size)]
            if not recent or len(cards) == 1:
                return self.get_card(cards[0])
            ids = json.dumps(recent + cards)
            lemmas = dict(conn.execute('''SELECT c.card_id,s.lemma_uid
                FROM cards c JOIN sense_index s USING(entry_source,entry_id)
                WHERE c.card_id IN (SELECT value FROM json_each(?))''', (ids,)))
            recent_lemmas = {lemmas[cid] for cid in recent if cid in lemmas}
            different = [cid for cid in cards if lemmas.get(cid) not in recent_lemmas]
            # If every candidate matches a recent lemma, keep the queue moving.
            pool = different or cards
            if len(pool) == 1 or not self.relations:
                return self.get_card(pool[0])
            self.relations.attach(conn)
            groups = {}
            for cid, gid in conn.execute('''SELECT DISTINCT c.card_id,r.cluster_id
                FROM cards c JOIN sense_index s USING(entry_source,entry_id)
                JOIN network.net_refs r USING(sense_uid)
                JOIN network.net_groups g USING(cluster_id)
                WHERE c.card_id IN (SELECT value FROM json_each(?))
                AND json_extract(g.payload,'$.kind')='Subgroup'
                AND EXISTS (SELECT 1 FROM json_each(g.payload,'$.members') m
                    WHERE json_extract(m.value,'$.member_ref.sense_uid')=s.sense_uid
                    AND NOT coalesce(json_extract(m.value,'$.candidate_only'),0))''',
                    (ids,)):
                groups.setdefault(cid, set()).add(gid)
        blocked = set().union(*(groups.get(cid, ()) for cid in recent))
        chosen = next((cid for cid in pool if not blocked.intersection(groups.get(cid, ()))), pool[0])
        return self.get_card(chosen)

    def in_scope(self, card_id):
        with self._connect_user() as conn:
            return bool(conn.execute(f'SELECT 1 FROM cards c WHERE c.card_id=? AND {IN_SCOPE}', (card_id,)).fetchone())

    def recognition_counts(self, lang, start, now, limit):
        with self._connect_user() as conn:
            enabled = bool(conn.execute("SELECT 1 FROM books WHERE lang=? AND study_mode='recognition' AND enabled=1 AND uninstalled=0", (lang,)).fetchone())
            if not enabled:
                return dict(enabled=False,new_available=0,new_total=0,introduced_today=0,
                            due_reviews=0,short_steps=0,daily_new_limit=limit)
            introduced = conn.execute('''SELECT count(*) FROM review_logs r JOIN cards c USING(card_id)
                WHERE c.lang=? AND r.card_type='recognition' AND r.reviewed_at>=? AND r.rowid=(
                SELECT f.rowid FROM review_logs f WHERE f.card_id=c.card_id ORDER BY f.reviewed_at,f.rowid LIMIT 1)''', (lang,start)).fetchone()[0]
            new, due, short = conn.execute(f'''WITH scoped AS (
                SELECT c.*, EXISTS(SELECT 1 FROM review_logs r WHERE r.card_id=c.card_id) AS introduced
                FROM cards c WHERE c.lang=? AND c.card_type='recognition' AND {IN_SCOPE}
                AND c.lifecycle_state IN ('new','active'))
                SELECT count(*) FILTER(WHERE NOT introduced AND (lifecycle_state='new' OR due_at<=?)),
                       count(*) FILTER(WHERE introduced AND (lifecycle_state='new' OR due_at<=?)),
                       count(*) FILTER(WHERE introduced AND lifecycle_state='active' AND json_extract(fsrs_state_json,'$.state') IN (1,3))
                FROM scoped''', (lang,now.isoformat(),now.isoformat())).fetchone()
        return dict(enabled=enabled,new_available=min(new,max(0,limit-introduced)),new_total=new,
                    introduced_today=introduced,due_reviews=due,short_steps=short,daily_new_limit=limit)

    def recognition_candidates(self, lang, now, *, new=False):
        with self._connect_user() as conn:
            rows = conn.execute(f'''SELECT c.* FROM cards c WHERE c.lang=? AND c.card_type='recognition'
                AND (c.lifecycle_state='new' OR (c.lifecycle_state='active' AND c.due_at<=?)) AND {IN_SCOPE}
                AND EXISTS(SELECT 1 FROM review_logs r WHERE r.card_id=c.card_id)=?
                ORDER BY EXISTS(SELECT 1 FROM study_turns t WHERE t.card_id=c.card_id) DESC,
                         c.due_at,c.created_at,c.rowid''', (lang,now.isoformat(),not new))
            for row in rows:
                yield self._row_to_card(row)
