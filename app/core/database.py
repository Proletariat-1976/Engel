"""Dual-SQLite database manager for Engel.

Separates read-only lexicon/seed databases from mutable user progress (`user_data.db`),
using WAL mode, busy_timeout, and a process-wide reentrant write lock for safety.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from fsrs import Card as FSRSCard
from app.core import migrations, usages
from app.core.books import BookStore

from app.core.models import (
    AppSettings,
    CardRecord,
    CardType,
    ContextItem,
    EntryItem,
    EntrySource,
    LifecycleState,
)
from app.paths import SEED_DB_PATH, SEEDS_DIR, USER_DB_PATH, ROOT_INDEX_PATH, ensure_runtime_dirs


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def local_day_start_utc_iso() -> str:
    """Return today's local midnight (00:00:00) converted to a UTC ISO string."""
    local_midnight = datetime.now().astimezone().replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return local_midnight.astimezone(timezone.utc).isoformat()


def _safe_json_list(raw: Any) -> list[Any]:
    if not raw:
        return []
    try:
        val = json.loads(raw) if isinstance(raw, str) else raw
    except (json.JSONDecodeError, TypeError):
        return []
    return val if isinstance(val, list) else []


def _safe_json_dict(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        val = json.loads(raw) if isinstance(raw, str) else raw
    except (json.JSONDecodeError, TypeError):
        return {}
    return val if isinstance(val, dict) else {}


class DatabaseManager(BookStore):
    """Manages read-only seed/lexicon DB and read-write user DB."""

    def __init__(
        self,
        seed_db_path: Path | None = None,
        user_db_path: Path | None = None,
        seeds_dir: Path | None = None,
        relations_db_path: Path | None = None,
        roots_db_path: Path | None = None,
    ) -> None:
        ensure_runtime_dirs()
        self.seed_db_path = seed_db_path or SEED_DB_PATH
        self.user_db_path = user_db_path or USER_DB_PATH
        self.seeds_dir = seeds_dir or SEEDS_DIR
        relation_name = self.user_db_path.name + '.relations.db'
        self.relations_db_path = relations_db_path or self.user_db_path.with_name(relation_name)
        root_name = 'roots.db' if self.user_db_path.name in ('user.db','user_data.db') else self.user_db_path.name+'.roots.db'
        self.roots_db_path = roots_db_path or self.user_db_path.with_name(root_name)
        stores = (self.seed_db_path, self.user_db_path, self.relations_db_path, self.roots_db_path,
                  self.seed_db_path.with_name('extensions.db'))
        if len({p.resolve() for p in stores}) != len(stores):
            raise ValueError('关系库须与词典和学习档案分开存储')
        self.relations = None
        self._roots = None
        self.seed_db_path.parent.mkdir(parents=True, exist_ok=True)
        self.user_db_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.RLock()
        self._transaction = threading.local()

    @contextmanager
    def study_transaction(self) -> Iterator[sqlite3.Connection]:
        """One synchronous session command, including reads and all nested card writes."""
        with self._connect_user(write=True) as conn:
            if getattr(self._transaction, 'conn', None) is not None:
                yield conn
                return
            conn.execute('BEGIN IMMEDIATE')
            self._transaction.conn = conn
            try:
                yield conn
            finally:
                del self._transaction.conn

    @contextmanager
    def _connect_user(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        active = getattr(self._transaction, 'conn', None)
        if active is not None:
            yield active
            return
        acquired = False
        conn: sqlite3.Connection | None = None
        try:
            if write:
                self._write_lock.acquire()
                acquired = True
            conn = sqlite3.connect(
                self.user_db_path.resolve().as_uri(), uri=True,
                timeout=10.0,
                check_same_thread=False,
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 10000;")
            conn.execute("PRAGMA foreign_keys = ON;")
            yield conn
            if write:
                conn.commit()
        except Exception:
            if write and conn is not None:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
            raise
        finally:
            if conn is not None:
                conn.close()
            if acquired:
                self._write_lock.release()

    @contextmanager
    def _connect_seed(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        acquired = False
        conn: sqlite3.Connection | None = None
        try:
            if write:
                self._write_lock.acquire()
                acquired = True
            if not write and self.seed_db_path.exists():
                uri = self.seed_db_path.resolve().as_uri() + "?mode=ro"
                conn = sqlite3.connect(uri, uri=True, timeout=10.0, check_same_thread=False)
            else:
                conn = sqlite3.connect(str(self.seed_db_path), timeout=10.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 10000;")
            yield conn
            if write:
                conn.commit()
        except Exception:
            if write and conn is not None:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
            raise
        finally:
            if conn is not None:
                conn.close()
            if acquired:
                self._write_lock.release()

    # ------------------------------------------------------------------
    # Initialization & seed compilation
    # ------------------------------------------------------------------

    @property
    def roots(self):
        # Profiles.database() can reopen an already initialized archive for
        # direct reads and receipt replay without running any user migrations.
        from app.core.root_store import RootStore
        if self._roots is None:
            self._roots = RootStore(self.roots_db_path, self)
        return self._roots

    def init_all(self) -> None:
        from app.core.relations import RelationStore
        self.relations = RelationStore(self.relations_db_path,self)
        self._roots = None
        # The public edition gets its index from wordbooks. Still create roots.db
        # for standalone updates and restores, and never discard an existing index.
        roots = self.roots
        if ROOT_INDEX_PATH.is_file():
            roots.ensure_builtin(ROOT_INDEX_PATH)
        with self._connect_user(write=True) as conn:
            version = migrations.begin(conn, self.user_db_path)
            migrations.execute_ddl(conn,
                """
                CREATE TABLE IF NOT EXISTS schema_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS custom_entries (
                    id TEXT PRIMARY KEY,
                    lang TEXT NOT NULL,
                    entry_type TEXT NOT NULL DEFAULT 'word_sense',
                    headword TEXT NOT NULL,
                    sense_key TEXT NOT NULL DEFAULT 'default',
                    pos TEXT NOT NULL DEFAULT '',
                    root_entry_id TEXT,
                    cefr_level TEXT NOT NULL DEFAULT '',
                    frequency_rank INTEGER,
                    ipa TEXT NOT NULL DEFAULT '',
                    gloss_zh TEXT NOT NULL,
                    gloss_l2 TEXT NOT NULL DEFAULT '',
                    etymology_note TEXT NOT NULL DEFAULT '',
                    cognates_json TEXT NOT NULL DEFAULT '[]',
                    morphology_json TEXT NOT NULL DEFAULT '{}',
                    audio_url TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS custom_contexts (
                    id TEXT PRIMARY KEY,
                    entry_source TEXT NOT NULL DEFAULT 'custom',
                    entry_id TEXT NOT NULL,
                    sentence TEXT NOT NULL,
                    target_form TEXT NOT NULL,
                    blank_answers_json TEXT NOT NULL DEFAULT '[]',
                    inflection_tier INTEGER NOT NULL DEFAULT 0,
                    tense_hint TEXT,
                    translation_zh TEXT NOT NULL DEFAULT '',
                    collocation_hint TEXT NOT NULL DEFAULT '',
                    valid_synonyms_json TEXT NOT NULL DEFAULT '[]',
                    synonym_notes_json TEXT NOT NULL DEFAULT '{}',
                    difficulty INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_custom_contexts_entry
                    ON custom_contexts(entry_source, entry_id);

                CREATE TABLE IF NOT EXISTS cards (
                    card_id TEXT PRIMARY KEY,
                    entry_source TEXT NOT NULL,
                    entry_id TEXT NOT NULL,
                    lang TEXT NOT NULL,
                    card_type TEXT NOT NULL,
                    lifecycle_state TEXT NOT NULL DEFAULT 'new',
                    stage INTEGER NOT NULL DEFAULT 1,
                    unlocked_tier INTEGER NOT NULL DEFAULT 0,
                    fsrs_version TEXT NOT NULL DEFAULT 'fsrs-6',
                    fsrs_state_json TEXT NOT NULL,
                    due_at TEXT,
                    encoded_at TEXT,
                    encoded_after_reviews INTEGER NOT NULL DEFAULT 0,
                    buried_until TEXT,
                    lapses INTEGER NOT NULL DEFAULT 0,
                    reps INTEGER NOT NULL DEFAULT 0,
                    last_context_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(entry_source, entry_id, card_type)
                );
                CREATE INDEX IF NOT EXISTS idx_cards_lang_state
                    ON cards(lang, lifecycle_state);
                CREATE INDEX IF NOT EXISTS idx_cards_due
                    ON cards(due_at);
                CREATE INDEX IF NOT EXISTS idx_cards_queue ON cards(lang,lifecycle_state,due_at,created_at);
                CREATE INDEX IF NOT EXISTS idx_encoded ON cards(lang,card_type,encoded_at);

                CREATE TABLE IF NOT EXISTS review_logs (
                    id TEXT PRIMARY KEY,
                    card_id TEXT NOT NULL,
                    context_id TEXT,
                    reviewed_at TEXT NOT NULL,
                    card_type TEXT NOT NULL,
                    stage INTEGER NOT NULL,
                    hint_level INTEGER NOT NULL,
                    user_input TEXT NOT NULL,
                    verdict TEXT NOT NULL,
                    rating INTEGER NOT NULL,
                    overridden INTEGER NOT NULL DEFAULT 0,
                    ttfk_ms INTEGER,
                    active_duration_ms INTEGER,
                    was_idle INTEGER NOT NULL DEFAULT 0,
                    error_tags_json TEXT NOT NULL DEFAULT '[]',
                    prev_fsrs_state_json TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_review_logs_card
                    ON review_logs(card_id, reviewed_at);
                CREATE INDEX IF NOT EXISTS idx_review_time ON review_logs(reviewed_at,card_id);
                CREATE TABLE IF NOT EXISTS recall_evidence (
                    log_id TEXT PRIMARY KEY REFERENCES review_logs(id) ON DELETE CASCADE,
                    payload TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS synonym_whitelist (
                    id TEXT PRIMARY KEY,
                    context_id TEXT NOT NULL,
                    synonym TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'user',
                    created_at TEXT NOT NULL,
                    UNIQUE(context_id, synonym)
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL
                );
                """
            )
            # Backward-compatible lightweight migrations for existing user_data.db
            ctx_cols = {
                r["name"] for r in conn.execute("PRAGMA table_info(custom_contexts)").fetchall()
            }
            if "synonym_notes_json" not in ctx_cols:
                conn.execute(
                    "ALTER TABLE custom_contexts ADD COLUMN synonym_notes_json TEXT NOT NULL DEFAULT '{}'"
                )
            if 'resume_state' not in {r['name'] for r in conn.execute('PRAGMA table_info(cards)')}:
                conn.execute('ALTER TABLE cards ADD COLUMN resume_state TEXT')
            migrations.create_tables(conn)
            # One rollback boundary for both files, including book membership and UIDs.
            conn.execute('ATTACH DATABASE ? AS seed', (self.seed_db_path.resolve().as_uri(),))
            self._sync_seed_database(conn)
            self._ensure_seed_cards(conn)
            self.init_books(conn)
            if version != migrations.SCHEMA_VERSION:
                for row in conn.execute('SELECT id,lang,headword FROM custom_entries'):
                    migrations.register(conn, 'custom', row['id'], row['lang'], row['headword'])
                conn.execute("INSERT OR REPLACE INTO schema_meta VALUES('version', ?)",
                             (str(migrations.SCHEMA_VERSION),))
                conn.execute('UPDATE projection_user_state SET dirty=1 WHERE id=1')
        self.relations.rebuild()

    def _compute_seeds_hash(self) -> str:
        hasher = hashlib.sha256()
        hasher.update(b"seed-schema-v3")
        if not self.seeds_dir.exists():
            return hasher.hexdigest()
        for p in sorted(self.seeds_dir.glob("*.json")):
            hasher.update(p.name.encode("utf-8"))
            hasher.update(p.read_bytes())
        return hasher.hexdigest()

    def _sync_seed_database(self, conn: sqlite3.Connection) -> None:
        seeds_hash = self._compute_seeds_hash()
        conn.execute(
            "CREATE TABLE IF NOT EXISTS seed.lexicon_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        row = conn.execute("SELECT value FROM seed.lexicon_meta WHERE key='seeds_hash'").fetchone()
        if row and row['value'] == seeds_hash:
            return

        # Parse and validate all seed files in memory BEFORE mutating lexicon_seed.db
        parsed_items: list[dict[str, Any]] = []
        if self.seeds_dir.exists():
            for seed_file in sorted(self.seeds_dir.glob("*.json")):
                items = json.loads(seed_file.read_text(encoding="utf-8"))
                if not isinstance(items, list):
                    raise ValueError(f"Seed file {seed_file.name} must contain a JSON array")
                parsed_items.extend(items)

        # Each profile has its own seed cache. A clean course install can retire a
        # language’s built-ins without changing the shipped seeds for other profiles.
        retired = {row[0] for row in conn.execute("SELECT lang FROM books WHERE kind='seed' AND uninstalled=1")}
        self._replace_seed_entries(conn, [item for item in parsed_items if item['lang'] not in retired], seeds_hash)

    @staticmethod
    def _replace_seed_entries(conn: sqlite3.Connection, parsed_items: list[dict[str, Any]],
                              seeds_hash: str) -> None:
        migrations.execute_ddl(conn, """
                CREATE TABLE IF NOT EXISTS seed.entries (
                    id TEXT PRIMARY KEY,
                    lang TEXT NOT NULL,
                    entry_type TEXT NOT NULL,
                    headword TEXT NOT NULL,
                    sense_key TEXT NOT NULL,
                    pos TEXT NOT NULL,
                    root_entry_id TEXT,
                    cefr_level TEXT NOT NULL,
                    frequency_rank INTEGER,
                    ipa TEXT NOT NULL,
                    gloss_zh TEXT NOT NULL,
                    gloss_l2 TEXT NOT NULL,
                    etymology_note TEXT NOT NULL,
                    cognates_json TEXT NOT NULL,
                    morphology_json TEXT NOT NULL,
                    audio_url TEXT
                );
                CREATE TABLE IF NOT EXISTS seed.contexts (
                    id TEXT PRIMARY KEY,
                    entry_id TEXT NOT NULL,
                    sentence TEXT NOT NULL,
                    target_form TEXT NOT NULL,
                    blank_answers_json TEXT NOT NULL,
                    inflection_tier INTEGER NOT NULL,
                    tense_hint TEXT,
                    translation_zh TEXT NOT NULL,
                    collocation_hint TEXT NOT NULL,
                    valid_synonyms_json TEXT NOT NULL,
                    synonym_notes_json TEXT NOT NULL DEFAULT '{}',
                    difficulty INTEGER NOT NULL,
                    FOREIGN KEY(entry_id) REFERENCES entries(id)
                );
        """)
        ctx_cols = {r['name'] for r in conn.execute('PRAGMA seed.table_info(contexts)')}
        if 'synonym_notes_json' not in ctx_cols:
            conn.execute("ALTER TABLE seed.contexts ADD COLUMN synonym_notes_json TEXT NOT NULL DEFAULT '{}'")
        conn.execute('CREATE INDEX IF NOT EXISTS seed.idx_seed_contexts_entry ON contexts(entry_id)')

        migrations.stage_seed_references(conn, [item['id'] for item in parsed_items])
        conn.execute('DELETE FROM seed.contexts')
        conn.execute('DELETE FROM seed.entries')
        conn.execute('DELETE FROM seed.lexicon_meta')
        for item in parsed_items:
            DatabaseManager._insert_seed_entry(conn, item)
        migrations.restore_seed_references(conn)
        conn.execute("INSERT INTO seed.lexicon_meta VALUES('seeds_hash', ?)", (seeds_hash,))

    @staticmethod
    def _insert_seed_entry(conn: sqlite3.Connection, item: dict[str, Any]) -> None:
        conn.execute(
            """
            INSERT INTO seed.entries (
                id, lang, entry_type, headword, sense_key, pos,
                root_entry_id, cefr_level, frequency_rank, ipa,
                gloss_zh, gloss_l2, etymology_note, cognates_json,
                morphology_json, audio_url
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item['id'], item['lang'], item.get('entry_type', 'word_sense'),
                item['headword'], item.get('sense_key', 'default'), item.get('pos', ''),
                item.get('root_entry_id'), item.get('cefr_level', ''), item.get('frequency_rank'),
                item.get('ipa', ''), item['gloss_zh'], item.get('gloss_l2', ''),
                item.get('etymology_note', ''), json.dumps(item.get('cognates', []), ensure_ascii=False),
                json.dumps(item.get('morphology', {}), ensure_ascii=False), item.get('audio_url'),
            ),
        )
        for ctx in item.get('contexts', []):
            blank_answers = ctx.get('blank_answers') or [ctx['target_form']]
            conn.execute(
                """
                INSERT INTO seed.contexts (
                    id, entry_id, sentence, target_form,
                    blank_answers_json, inflection_tier, tense_hint,
                    translation_zh, collocation_hint,
                    valid_synonyms_json, synonym_notes_json, difficulty
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ctx['id'], item['id'], ctx['sentence'], ctx['target_form'],
                    json.dumps(blank_answers, ensure_ascii=False), int(ctx.get('inflection_tier', 0)),
                    ctx.get('tense_hint'), ctx.get('translation_zh', ''), ctx.get('collocation_hint', ''),
                    json.dumps(ctx.get('valid_synonyms', []), ensure_ascii=False),
                    json.dumps(ctx.get('synonym_notes', {}), ensure_ascii=False), int(ctx.get('difficulty', 1)),
                ),
            )

    @staticmethod
    def _ensure_seed_cards(conn: sqlite3.Connection) -> None:
        # Never delete old cards, including unreviewed drills. SessionManager
        # already checks whether the current plugin can play a drill.
        now = utc_now_iso()
        for row in conn.execute('SELECT id, lang, headword FROM seed.entries'):
            migrations.register(conn, 'seed', row['id'], row['lang'], row['headword'])
            if conn.execute("""SELECT 1 FROM cards WHERE entry_source='seed'
                    AND entry_id=? AND card_type='concept_recall'""", (row['id'],)).fetchone():
                continue
            conn.execute(
                """INSERT INTO cards (
                    card_id, entry_source, entry_id, lang, card_type,
                    lifecycle_state, stage, unlocked_tier, fsrs_version,
                    fsrs_state_json, due_at, created_at, updated_at
                ) VALUES (?, 'seed', ?, ?, 'concept_recall', 'new', 1, 0, 'fsrs-6', ?, ?, ?, ?)""",
                (str(uuid.uuid4()), row['id'], row['lang'], json.dumps(FSRSCard().to_dict()), now, now, now),
            )

    # ------------------------------------------------------------------
    # Entry & Context Queries
    # ------------------------------------------------------------------

    def _row_to_entry(
        self,
        row: sqlite3.Row,
        entry_source: EntrySource,
        contexts: list[ContextItem],
    ) -> EntryItem:
        return EntryItem(
            id=row["id"],
            entry_source=entry_source,
            lang=row["lang"],
            entry_type=row["entry_type"],
            headword=row["headword"],
            sense_key=row["sense_key"],
            pos=row["pos"],
            root_entry_id=row["root_entry_id"],
            cefr_level=row["cefr_level"],
            frequency_rank=row["frequency_rank"],
            ipa=row["ipa"],
            gloss_zh=row["gloss_zh"],
            gloss_l2=row["gloss_l2"],
            etymology_note=row["etymology_note"],
            cognates=_safe_json_list(row["cognates_json"]),
            morphology=_safe_json_dict(row["morphology_json"]),
            audio_url=row["audio_url"],
            contexts=contexts,
        )

    def _row_to_context(
        self,
        r: sqlite3.Row,
        entry_source: EntrySource,
    ) -> ContextItem:
        blanks = [str(x) for x in _safe_json_list(r["blank_answers_json"]) if str(x).strip()]
        if not blanks and r['target_form']:
            blanks = [r['target_form']]
        syns = [str(x) for x in _safe_json_list(r["valid_synonyms_json"]) if str(x).strip()]
        raw_notes = _safe_json_dict(r["synonym_notes_json"]) if "synonym_notes_json" in r.keys() else {}
        notes = {str(k): str(v) for k, v in raw_notes.items() if k and v is not None}
        return ContextItem(
            id=r["id"],
            entry_id=r["entry_id"],
            entry_source=entry_source,
            sentence=r["sentence"],
            target_form=r["target_form"],
            blank_answers=blanks,
            inflection_tier=int(r["inflection_tier"] or 0),
            tense_hint=r["tense_hint"],
            translation_zh=r["translation_zh"] or "",
            collocation_hint=r["collocation_hint"] or "",
            valid_synonyms=syns,
            synonym_notes=notes,
            difficulty=int(r["difficulty"] or 1),
        )

    def _get_whitelist_map(self, uconn: sqlite3.Connection, context_ids: list[str]) -> dict[str, list[str]]:
        if not context_ids:
            return {}
        result: dict[str, list[str]] = {}
        # Chunk IN-clause to stay safely below SQLite's variable limit (999)
        chunk_size = 500
        for i in range(0, len(context_ids), chunk_size):
            batch = context_ids[i : i + chunk_size]
            placeholders = ",".join("?" for _ in batch)
            rows = uconn.execute(
                f"SELECT context_id, synonym FROM synonym_whitelist WHERE context_id IN ({placeholders})",
                batch,
            ).fetchall()
            for r in rows:
                result.setdefault(r["context_id"], []).append(r["synonym"])
        return result

    def _merge_whitelist(self, contexts: list[ContextItem], wl_map: dict[str, list[str]]) -> None:
        for ctx in contexts:
            extras = wl_map.get(ctx.id)
            if not extras:
                continue
            merged = list(ctx.valid_synonyms)
            seen_lower = {s.lower() for s in merged}
            for syn in extras:
                if syn.lower() not in seen_lower:
                    merged.append(syn)
                    seen_lower.add(syn.lower())
            ctx.valid_synonyms = merged

    def _load_contexts_for_entry(
        self, entry_source: EntrySource, entry_id: str
    ) -> list[ContextItem]:
        contexts: list[ContextItem] = []
        if entry_source == "seed" and self.seed_db_path.exists():
            with self._connect_seed(write=False) as sconn:
                rows = sconn.execute(
                    "SELECT * FROM contexts WHERE entry_id = ? ORDER BY inflection_tier, difficulty, id",
                    (entry_id,),
                ).fetchall()
                for r in rows:
                    contexts.append(self._row_to_context(r, "seed"))
        with self._connect_user(write=False) as uconn:
            extra_rows = uconn.execute(
                """
                SELECT * FROM custom_contexts
                WHERE entry_source = ? AND entry_id = ?
                ORDER BY inflection_tier, difficulty, created_at
                """,
                (entry_source, entry_id),
            ).fetchall()
            for r in extra_rows:
                contexts.append(self._row_to_context(r, entry_source))
            wl_map = self._get_whitelist_map(uconn, [c.id for c in contexts])
            self._merge_whitelist(contexts, wl_map)
        return contexts

    def get_entry(self, entry_source: EntrySource, entry_id: str) -> EntryItem | None:
        if entry_source == "seed":
            if not self.seed_db_path.exists():
                return None
            with self._connect_seed(write=False) as sconn:
                row = sconn.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
                if not row:
                    return None
                contexts = self._load_contexts_for_entry("seed", entry_id)
                from app.core.catalog import enrich
                with self._connect_user() as user:
                    return enrich(user, self._row_to_entry(row, 'seed', contexts))
        if entry_source != "custom":
            return None
        with self._connect_user(write=False) as uconn:
            row = uconn.execute("SELECT * FROM custom_entries WHERE id = ?", (entry_id,)).fetchone()
            if not row:
                return None
            contexts = self._load_contexts_for_entry("custom", entry_id)
            from app.core.catalog import enrich
            return enrich(uconn, self._row_to_entry(row, 'custom', contexts))

    def relation_display_groups(self, entry: EntryItem, usage_id: str = '', *, groups=None, dictionary=False) -> list[dict]:
        """Return group comparisons scoped to enabled installed books only."""
        if not getattr(self, 'relations', None) or not entry.sense_uid:
            return []
        ref = {'sense_uid': entry.sense_uid, 'usage_id': usage_id}
        if groups is None:
            groups = self.relations.groups_for(ref,entry.lang)
        if not groups:
            return []
        uids = {m['member_ref']['sense_uid'] for g in groups for m in g['members'] if 'sense_uid' in m['member_ref']}
        with self._connect_user() as conn:
            # Drive lookup from the small member set, not every enabled card.
            rows = conn.execute('''SELECT s.sense_uid,m.level,s.entry_source,s.entry_id
                FROM json_each(?) j CROSS JOIN sense_index s ON s.sense_uid=j.value
                CROSS JOIN book_entries m USING(entry_source,entry_id)
                CROSS JOIN books b ON b.id=m.book_id AND b.lang=? AND b.enabled=1 AND b.uninstalled=0
                WHERE (b.level='' OR b.level=m.level)''', (json.dumps(list(uids)),entry.lang)).fetchall()
        from app.core.books import LEVELS
        installed = {}
        for row in rows:
            old = installed.get(row['sense_uid'])
            if not old or LEVELS.index(self._level(row['level'])) < LEVELS.index(self._level(old['level'])):
                installed[row['sense_uid']] = row
        if entry.sense_uid not in installed:
            return []
        for group in groups:
            for member in group['members']:
                row = installed.get(member['member_ref'].get('sense_uid'))
                if row:
                    member.update(cefr_level=row['level'] if row['level']!='?' else member.get('cefr_level',''),
                                  entry_source=row['entry_source'],entry_id=row['entry_id'])
        level = installed[entry.sense_uid]['level']
        ceiling = entry.cefr_level if level == '?' else level
        return self.relations.visible_groups(ref, entry.lang, set(installed),
                                             '' if dictionary else ceiling, groups=groups)

    def display_notes(self, entry, usage_id='', *, dictionary=False):
        """Do not let legacy reveal panels bypass the network's scope filter."""
        ref = dict(sense_uid=entry.sense_uid,usage_id=usage_id)
        store = getattr(self,'relations',None)
        groups = store.groups_for(ref,entry.lang) if store and entry.sense_uid else []
        # A network book can have ungrouped readings. Its legacy approvals are
        # grading inputs, not links to identified, level-checked senses.
        source = entry.provenance.get('book_uid')
        hide_legacy = bool(groups) or (store and source and (entry.sense_synonyms or entry.confusables)
                                      and store.has_source(source))
        root_data = self.roots.for_entry(entry.sense_uid, entry.lang, usage_id) if entry.sense_uid else {}
        return dict(relation_groups=self.relation_display_groups(entry, usage_id, groups=groups, dictionary=dictionary),
                    sense_synonyms={} if hide_legacy else entry.sense_synonyms,
                    confusables={} if hide_legacy else entry.confusables,
                    root_data=root_data)

    def find_by_sense_uid(self, lang: str, sense_uid: str) -> EntryItem | None:
        with self._connect_user() as conn:
            row=conn.execute('''SELECT s.entry_source,s.entry_id FROM sense_index s JOIN lemmas l USING(lemma_uid)
                WHERE l.lang=? AND (s.sense_uid=? OR s.sense_uid=(SELECT sense_uid FROM sense_aliases WHERE alias=?))''',
                (lang,sense_uid,sense_uid)).fetchone()
        return self.get_entry(*row) if row else None

    def revise_entry(self, entry_id, patch):
        from app.core.relation_sync import revise_entry
        return revise_entry(self,entry_id,patch)

    def revise_context(self, context_id, patch):
        from app.core.relation_sync import revise_context
        return revise_context(self,context_id,patch)

    def find_root_entry(self, lang: str, root_entry_id: str | None) -> EntryItem | None:
        if not root_entry_id:
            return None
        entry = self.get_entry("seed", root_entry_id)
        if entry and entry.lang == lang:
            return entry
        custom = self.get_entry("custom", root_entry_id)
        if custom and custom.lang == lang:
            return custom
        return None

    def resolve_root_entry(self, entry: EntryItem) -> EntryItem | None:
        """Resolve a study root, not merely a retained dictionary identity."""
        root = self.find_root_entry(entry.lang, entry.root_entry_id)
        if entry.lang != 'de':
            return root

        def distinct(item):
            return item is not None and (item.entry_source, item.id) != (entry.entry_source, entry.id)

        if not distinct(root):
            ref = entry.extra_fields.get('root_sense_uid')
            if not isinstance(ref, str) or not ref:
                return None
            root = self.find_by_sense_uid(entry.lang, ref)
            if not distinct(root):
                return None
        # Disabling or removing a book preserves its senses and scheduling records.
        card = self.get_card_by_entry(root.entry_source, root.id, 'concept_recall')
        return root if card and self.in_scope(card.card_id) else None

    def count_entries_by_lang(self, lang: str) -> int:
        total = 0
        if self.seed_db_path.exists():
            with self._connect_seed(write=False) as sconn:
                row = sconn.execute("SELECT COUNT(*) AS cnt FROM entries WHERE lang = ?", (lang,)).fetchone()
                total += int(row["cnt"]) if row else 0
        with self._connect_user(write=False) as uconn:
            row = uconn.execute("SELECT COUNT(*) AS cnt FROM custom_entries WHERE lang = ?", (lang,)).fetchone()
            total += int(row["cnt"]) if row else 0
        return total

    def list_dedup_keys_by_lang(self, lang: str | None = None) -> list[dict[str, str]]:
        """Lightweight metadata scan for batch-import duplicate checking (zero context N+1)."""
        rows_out: list[dict[str, str]] = []
        if self.seed_db_path.exists():
            with self._connect_seed(write=False) as sconn:
                q = "SELECT id, lang, headword, gloss_zh, sense_key, pos FROM entries"
                params: list[Any] = []
                if lang:
                    q += " WHERE lang = ?"
                    params.append(lang)
                for r in sconn.execute(q, params).fetchall():
                    rows_out.append(
                        {
                            "entry_source": "seed",
                            "sense_key": r["sense_key"], "pos": r["pos"],
                            "id": r["id"],
                            "lang": r["lang"],
                            "headword": r["headword"],
                            "gloss_zh": r["gloss_zh"],
                        }
                    )
        with self._connect_user(write=False) as uconn:
            q = "SELECT id, lang, headword, gloss_zh, sense_key, pos FROM custom_entries"
            params = []
            if lang:
                q += " WHERE lang = ?"
                params.append(lang)
            for r in uconn.execute(q, params).fetchall():
                rows_out.append(
                    {
                        "entry_source": "custom",
                        "sense_key": r["sense_key"], "pos": r["pos"],
                        "id": r["id"],
                        "lang": r["lang"],
                        "headword": r["headword"],
                        "gloss_zh": r["gloss_zh"],
                    }
                )
        return rows_out

    def list_entries_with_cards(
        self,
        lang: str | None = None,
        search: str | None = None,
        include_suspended: bool = True,
    ) -> list[dict[str, Any]]:
        if search and search.strip():
            rows, _ = self.library_page(lang, search, include_suspended, limit=-1)
            return [{'entry': row['entry'], 'cards': row['cards']} for row in rows]
        seed_rows: list[sqlite3.Row] = []
        seed_ctx_by_entry: dict[str, list[ContextItem]] = {}
        if self.seed_db_path.exists():
            with self._connect_seed(write=False) as sconn:
                q = "SELECT * FROM entries"
                params: list[Any] = []
                if lang:
                    q += " WHERE lang = ?"
                    params.append(lang)
                q += " ORDER BY lang, frequency_rank IS NULL, frequency_rank, headword"
                seed_rows = sconn.execute(q, params).fetchall()
                if seed_rows:
                    if lang:
                        crows = sconn.execute(
                            """
                            SELECT c.* FROM contexts c
                            JOIN entries e ON c.entry_id = e.id
                            WHERE e.lang = ?
                            ORDER BY c.inflection_tier, c.difficulty, c.id
                            """,
                            (lang,),
                        ).fetchall()
                    else:
                        crows = sconn.execute(
                            "SELECT * FROM contexts ORDER BY inflection_tier, difficulty, id"
                        ).fetchall()
                    for r in crows:
                        seed_ctx_by_entry.setdefault(r["entry_id"], []).append(
                            self._row_to_context(r, "seed")
                        )

        with self._connect_user(write=False) as uconn:
            q = "SELECT * FROM custom_entries"
            params = []
            if lang:
                q += " WHERE lang = ?"
                params.append(lang)
            q += " ORDER BY created_at DESC"
            custom_rows = uconn.execute(q, params).fetchall()

            extra_ctx_by_key: dict[tuple[str, str], list[ContextItem]] = {}
            for r in uconn.execute(
                "SELECT * FROM custom_contexts ORDER BY inflection_tier, difficulty, created_at"
            ).fetchall():
                src: EntrySource = "seed" if r["entry_source"] == "seed" else "custom"
                extra_ctx_by_key.setdefault((src, r["entry_id"]), []).append(
                    self._row_to_context(r, src)
                )

            if lang:
                card_rows = uconn.execute("SELECT * FROM cards WHERE lang = ?", (lang,)).fetchall()
            else:
                card_rows = uconn.execute("SELECT * FROM cards").fetchall()

            all_ctx_ids: list[str] = []
            for clist in seed_ctx_by_entry.values():
                all_ctx_ids.extend(c.id for c in clist)
            for clist in extra_ctx_by_key.values():
                all_ctx_ids.extend(c.id for c in clist)
            wl_map = self._get_whitelist_map(uconn, all_ctx_ids)
            indexes = {(r['entry_source'], r['entry_id']): r for r in uconn.execute('SELECT * FROM sense_index')}
            notes = {r[0]: json.loads(r[1]) for r in uconn.execute('SELECT * FROM context_meta')}

        entries: list[EntryItem] = []
        for row in seed_rows:
            ctxs = list(seed_ctx_by_entry.get(row["id"], [])) + list(
                extra_ctx_by_key.get(("seed", row["id"]), [])
            )
            self._merge_whitelist(ctxs, wl_map)
            entries.append(self._row_to_entry(row, "seed", ctxs))
        for row in custom_rows:
            ctxs = list(extra_ctx_by_key.get(("custom", row["id"]), []))
            self._merge_whitelist(ctxs, wl_map)
            entries.append(self._row_to_entry(row, "custom", ctxs))

        cards_by_key: dict[tuple[str, str], list[CardRecord]] = {}
        for cr in card_rows:
            rec = self._row_to_card(cr)
            cards_by_key.setdefault((rec.entry_source, rec.entry_id), []).append(rec)

        results: list[dict[str, Any]] = []
        from app.core.catalog import enrich
        for ent in entries:
            enrich(None, ent, indexes.get((ent.entry_source, ent.id), {}), notes)
            entry_cards = cards_by_key.get((ent.entry_source, ent.id), [])
            if not include_suspended and entry_cards and all(
                c.lifecycle_state == "suspended" for c in entry_cards
            ):
                continue
            results.append(
                {
                    "entry": ent.model_dump(),
                    "cards": [c.model_dump() for c in entry_cards],
                }
            )
        return results

    # ------------------------------------------------------------------
    # Custom Entry CRUD & Extra Contexts
    # ------------------------------------------------------------------

    def _normalize_context_item(
        self,
        entry_source: EntrySource,
        entry_id: str,
        ctx: dict[str, Any],
        default_target: str = "",
        default_id: str | None = None,
        *, recognition: bool = False,
    ) -> ContextItem:
        sentence = str(ctx.get("sentence") or "").strip()
        if not sentence:
            raise ValueError("例句 sentence 不能为空")
        if recognition:
            from app.core.exchange import validate_recognition
            validate_recognition({'contexts': [ctx]}, require_gloss=False)
            return ContextItem(id=default_id or f'extra_{uuid.uuid4().hex[:10]}', entry_id=entry_id,
                               entry_source=entry_source, sentence=sentence, target_form='', blank_answers=[],
                               translation_zh=ctx['translation_zh'].strip(), collocation_hint=ctx.get('collocation_hint', ''),
                               translation_en=ctx.get('translation_en', ''))
        target_form = str(ctx.get("target_form") or default_target).strip()
        if not target_form:
            raise ValueError("例句 target_form 不能为空")
        raw_blanks = ctx.get("blank_answers")
        if isinstance(raw_blanks, list):
            blank_answers = [str(x).strip() for x in raw_blanks if str(x).strip()]
        elif isinstance(raw_blanks, str) and raw_blanks.strip():
            blank_answers = [raw_blanks.strip()]
        else:
            blank_answers = []
        if not blank_answers:
            blank_answers = [target_form]
        if sentence.count('___') != len(blank_answers):
            raise ValueError('例句中 ___ 的数量必须与答案数量一致')
        valid_targets = {' ... '.join(blank_answers), ' '.join(blank_answers)}  # Legacy joined surfaces also remain valid.
        if target_form not in valid_targets or any('___' in answer for answer in blank_answers):
            raise ValueError('题槽答案与目标词形不一致')
        raw_syns = ctx.get("valid_synonyms")
        if isinstance(raw_syns, list):
            valid_synonyms = [str(x).strip() for x in raw_syns if str(x).strip()]
        elif isinstance(raw_syns, str) and raw_syns.strip():
            valid_synonyms = [raw_syns.strip()]
        else:
            valid_synonyms = []
        raw_notes = ctx.get("synonym_notes")
        synonym_notes = (
            {str(k).strip(): str(v).strip() for k, v in raw_notes.items() if str(k).strip() and v is not None}
            if isinstance(raw_notes, dict)
            else {}
        )
        tense_raw = ctx.get("tense_hint")
        tense_hint = str(tense_raw).strip() if tense_raw is not None and str(tense_raw).strip() else None
        ctx_id = str(ctx.get("id") or default_id or f"extra_{uuid.uuid4().hex[:10]}")
        return ContextItem(
            id=ctx_id,
            entry_id=entry_id,
            entry_source=entry_source,
            sentence=sentence,
            target_form=target_form,
            blank_answers=blank_answers,
            inflection_tier=max(0, min(2, int(ctx.get("inflection_tier") or 0))),
            tense_hint=tense_hint,
            translation_zh=str(ctx.get("translation_zh") or "").strip(),
            translation_en=str(ctx.get('translation_en') or '').strip(),
            collocation_hint=str(ctx.get("collocation_hint") or "").strip(),
            valid_synonyms=valid_synonyms,
            synonym_notes=synonym_notes,
            difficulty=max(1, min(5, int(ctx.get("difficulty") or 1))),
            usage_id=ctx.get('usage_id', ''),
            subgroup_id=ctx.get('subgroup_id', ''),
        )

    @staticmethod
    def _save_usage(conn, ctx: ContextItem) -> None:
        notes = {k: getattr(ctx, k) for k in ('usage_id', 'subgroup_id', 'translation_en') if getattr(ctx, k)}
        if notes:
            conn.execute('INSERT INTO context_meta VALUES(?,?)', (ctx.id, json.dumps(notes, ensure_ascii=False)))

    def create_custom_entry(
        self,
        payload: dict[str, Any],
        skip_stage0: bool = False,
        *, book_id: str | None = None, connection: sqlite3.Connection | None = None,
        allow_pending: bool = False,
    ) -> tuple[EntryItem, CardRecord | None]:
        with (nullcontext(connection) if connection is not None else self._connect_user(write=True)) as conn:
            with (self.relations.preserving_clean(conn) if connection is None and self.relations else nullcontext()):
                lang = str(payload.get('lang') or '').strip()
                target = self.target_book(conn, lang, book_id, capture=True)
                entry, card = self._create_book_entry(conn, target, payload, skip_stage0, allow_pending)
                if connection is None:
                    self.relations.refresh(conn, [entry.sense_uid])
                return entry, card

    def _create_book_entry(self, connection, target, payload, skip_stage0, allow_pending):
        recognition = self.book_mode(connection, target) == 'recognition'
        now = utc_now_iso()
        entry_id = str(payload.get("id") or f"custom_{uuid.uuid4().hex[:12]}")
        lang = str(payload.get("lang") or "").strip()
        headword = str(payload.get("headword") or "").strip()
        gloss_zh = str(payload.get("gloss_zh") or "").strip()
        bridge = gloss_zh if recognition else usages.bridge_gloss(payload)
        if not lang or not headword or (not bridge and not allow_pending):
            raise ValueError("lang / headword / 桥接释义不能为空")

        contexts_in = payload.get("contexts") or []
        if recognition:
            from app.core.exchange import validate_recognition
            validate_recognition(payload, require_gloss=not allow_pending)
        elif not contexts_in:
            contexts_in = [
                {
                    "sentence": "___",
                    "target_form": headword,
                    "blank_answers": [headword],
                    "inflection_tier": 0,
                }
            ]

        validated_contexts = [
            self._normalize_context_item(
                "custom",
                entry_id,
                ctx,
                default_target=headword,
                default_id=f"{entry_id}_c{idx + 1}_{uuid.uuid4().hex[:4]}",
                recognition=recognition,
            )
            for idx, ctx in enumerate(contexts_in)
        ]

        raw_cognates = payload.get("cognates")
        cognates = (
            [str(x).strip() for x in raw_cognates if str(x).strip()]
            if isinstance(raw_cognates, list)
            else ([str(raw_cognates).strip()] if isinstance(raw_cognates, str) and raw_cognates.strip() else [])
        )
        raw_morph = payload.get("morphology")
        morphology = raw_morph if isinstance(raw_morph, dict) else {}

        # Validate EntryItem via Pydantic BEFORE committing anything to SQLite
        validated_entry = EntryItem(
            id=entry_id,
            entry_source="custom",
            lang=lang,
            entry_type=payload.get("entry_type") or "word_sense",
            headword=headword,
            sense_key=str(payload.get("sense_key") or "custom"),
            pos=str(payload.get("pos") or "").strip(),
            root_entry_id=payload.get("root_entry_id") or None,
            cefr_level=str(payload.get("cefr_level") or "").strip(),
            frequency_rank=payload.get("frequency_rank"),
            ipa=str(payload.get("ipa") or "").strip(),
            gloss_zh=gloss_zh,
            gloss_l2=str(payload.get("gloss_l2") or "").strip(),
            etymology_note=str(payload.get("etymology_note") or "").strip(),
            cognates=cognates,
            morphology=morphology,
            audio_url=payload.get("audio_url") or None,
            extra_fields=payload.get('extra_fields', {}),
            contexts=validated_contexts,
        )
        usages.validate({**payload, **validated_entry.model_dump()})

        with nullcontext(connection) as uconn:
            uconn.execute(
                """
                INSERT INTO custom_entries (
                    id, lang, entry_type, headword, sense_key, pos,
                    root_entry_id, cefr_level, frequency_rank, ipa,
                    gloss_zh, gloss_l2, etymology_note, cognates_json,
                    morphology_json, audio_url, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    validated_entry.id,
                    validated_entry.lang,
                    validated_entry.entry_type,
                    validated_entry.headword,
                    validated_entry.sense_key,
                    validated_entry.pos,
                    validated_entry.root_entry_id,
                    validated_entry.cefr_level,
                    validated_entry.frequency_rank,
                    validated_entry.ipa,
                    validated_entry.gloss_zh,
                    validated_entry.gloss_l2,
                    validated_entry.etymology_note,
                    json.dumps(validated_entry.cognates, ensure_ascii=False),
                    json.dumps(validated_entry.morphology, ensure_ascii=False),
                    validated_entry.audio_url,
                    now,
                    now,
                ),
            )
            for c_item in validated_contexts:
                uconn.execute(
                    """
                    INSERT INTO custom_contexts (
                        id, entry_source, entry_id, sentence, target_form,
                        blank_answers_json, inflection_tier, tense_hint,
                        translation_zh, collocation_hint, valid_synonyms_json,
                        synonym_notes_json, difficulty, created_at
                    ) VALUES (?, 'custom', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        c_item.id,
                        validated_entry.id,
                        c_item.sentence,
                        c_item.target_form,
                        json.dumps(c_item.blank_answers, ensure_ascii=False),
                        c_item.inflection_tier,
                        c_item.tense_hint,
                        c_item.translation_zh,
                        c_item.collocation_hint,
                        json.dumps(c_item.valid_synonyms, ensure_ascii=False),
                        json.dumps(c_item.synonym_notes, ensure_ascii=False),
                        c_item.difficulty,
                        now,
                    ),
                )
                self._save_usage(uconn, c_item)

            from app.core.catalog import register_entry
            register_entry(uconn, validated_entry, payload)
            self.link_entry(uconn, target, 'custom', entry_id, validated_entry.cefr_level)
            if 'holdout' in payload:
                from app.core import holdouts
                holdouts.install(uconn, target, validated_entry.sense_uid, payload['holdout'])
            if recognition or target != f'personal_{lang}':
                uconn.executemany("INSERT INTO book_contexts VALUES(?,?,'custom',?)",
                                  ((c.id, target, entry_id) for c in validated_contexts if c.sentence != '___'))
            card = self.ensure_book_card(uconn, target, 'custom', entry_id, lang, playable=bridge, skip_stage0=skip_stage0)
        return validated_entry, card

    def get_card_ids_for_custom_entry(self, entry_id: str) -> list[str]:
        with self._connect_user(write=False) as uconn:
            return [
                r["card_id"]
                for r in uconn.execute(
                    "SELECT card_id FROM cards WHERE entry_source = 'custom' AND entry_id = ?",
                    (entry_id,),
                ).fetchall()
            ]

    def delete_custom_entry(self, entry_id: str) -> bool:
        with self._connect_user(write=True) as uconn:
            with (self.relations.preserving_clean(uconn) if self.relations else nullcontext()):
                identity = uconn.execute("SELECT sense_uid FROM sense_index WHERE entry_source='custom' AND entry_id=?",(entry_id,)).fetchone()
                cur = uconn.execute("DELETE FROM custom_entries WHERE id = ?", (entry_id,))
                if cur.rowcount == 0:
                    return False
                uconn.execute("DELETE FROM sense_index WHERE entry_source='custom' AND entry_id=?", (entry_id,))
                uconn.execute("DELETE FROM context_meta WHERE context_id IN (SELECT id FROM custom_contexts WHERE entry_source='custom' AND entry_id=?)", (entry_id,))
                uconn.execute("DELETE FROM book_entries WHERE entry_source='custom' AND entry_id=?", (entry_id,))
                ctx_ids = [
                    r["id"]
                    for r in uconn.execute(
                        "SELECT id FROM custom_contexts WHERE entry_source = 'custom' AND entry_id = ?",
                        (entry_id,),
                    ).fetchall()
                ]
                if ctx_ids:
                    ph = ",".join("?" for _ in ctx_ids)
                    uconn.execute(f"DELETE FROM synonym_whitelist WHERE context_id IN ({ph})", ctx_ids)
                uconn.execute(
                    "DELETE FROM custom_contexts WHERE entry_source = 'custom' AND entry_id = ?",
                    (entry_id,),
                )
                card_ids = [
                    r["card_id"]
                    for r in uconn.execute(
                        "SELECT card_id FROM cards WHERE entry_source = 'custom' AND entry_id = ?",
                        (entry_id,),
                    ).fetchall()
                ]
                if card_ids:
                    ph = ",".join("?" for _ in card_ids)
                    uconn.execute(f'''DELETE FROM context_meta WHERE json_type(payload,'$._archived_holdout')='object'
                        AND context_id IN (SELECT context_id FROM review_logs WHERE card_id IN ({ph}))''', card_ids)
                    uconn.execute(f"DELETE FROM review_logs WHERE card_id IN ({ph})", card_ids)
                uconn.execute(
                    "DELETE FROM cards WHERE entry_source = 'custom' AND entry_id = ?",
                    (entry_id,),
                )
                if identity:
                    self.relations.refresh(uconn,[identity[0]])
                    uconn.execute('DELETE FROM entry_baselines WHERE entry_key=?',(identity[0],))
                return True

    def add_extra_context(
        self,
        entry_source: EntrySource,
        entry_id: str,
        ctx: dict[str, Any],
        *, book_id: str | None = None, connection: sqlite3.Connection | None = None,
    ) -> ContextItem:
        if entry_source not in ("seed", "custom"):
            raise ValueError(f"不支持的词条来源: {entry_source}")
        now = utc_now_iso()
        with (nullcontext(connection) if connection is not None else self._connect_user(write=True)) as uconn:
            with (self.relations.preserving_clean(uconn) if connection is None and self.relations else nullcontext()):
                if book_id and not uconn.execute('SELECT 1 FROM book_entries WHERE book_id=? AND entry_source=? AND entry_id=?',
                                                 (book_id,entry_source,entry_id)).fetchone():
                    raise ValueError('该义项不属于所选词书')
                recognition = bool(book_id and self.book_mode(uconn, book_id) == 'recognition')
                c_item = self._normalize_context_item(entry_source, entry_id, ctx, recognition=recognition)
                row = uconn.execute('SELECT payload FROM sense_index WHERE entry_source=? AND entry_id=?',
                                    (entry_source, entry_id)).fetchone()
                if not recognition:
                    usages.for_context(json.loads(row[0]) if row else {}, c_item)
                if connection is None:
                    self._validate_context_scope(uconn, c_item, book_id, recognition)
                uconn.execute(
                    """
                    INSERT INTO custom_contexts (
                        id, entry_source, entry_id, sentence, target_form,
                        blank_answers_json, inflection_tier, tense_hint,
                        translation_zh, collocation_hint, valid_synonyms_json,
                        synonym_notes_json, difficulty, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        c_item.id,
                        entry_source,
                        entry_id,
                        c_item.sentence,
                        c_item.target_form,
                        json.dumps(c_item.blank_answers, ensure_ascii=False),
                        c_item.inflection_tier,
                        c_item.tense_hint,
                        c_item.translation_zh,
                        c_item.collocation_hint,
                        json.dumps(c_item.valid_synonyms, ensure_ascii=False),
                        json.dumps(c_item.synonym_notes, ensure_ascii=False),
                        c_item.difficulty,
                        now,
                    ),
                )
                if book_id:
                    uconn.execute('INSERT INTO book_contexts VALUES(?,?,?,?)', (c_item.id, book_id, entry_source, entry_id))
                self._save_usage(uconn, c_item)
                if connection is None:
                    uid = uconn.execute('SELECT sense_uid FROM sense_index WHERE entry_source=? AND entry_id=?',
                                        (entry_source,entry_id)).fetchone()
                    if uid:
                        self.relations.refresh(uconn,[uid[0]])
        return c_item

    def _validate_context_scope(self, conn, ctx, book_id, recognition, *, exclude=None):
        from app.core.catalog import _attach, _context_key

        _attach(self, conn)
        source, eid = ctx.entry_source, ctx.entry_id
        if not book_id and not conn.execute('''SELECT 1 FROM book_entries m JOIN books b ON b.id=m.book_id
                WHERE m.entry_source=? AND m.entry_id=? AND b.study_mode='recall' ''', (source, eid)).fetchone():
            if conn.execute('''SELECT 1 FROM book_entries m JOIN books b ON b.id=m.book_id
                    WHERE m.entry_source=? AND m.entry_id=? AND b.study_mode='recognition' ''', (source, eid)).fetchone():
                raise ValueError('此词条只在认读册，请指定认读册并填写完整例句和中译')
        rows = list(conn.execute('''SELECT x.*,coalesce(b.book_id,json_extract(n.payload,'$.owner_book')) AS owner
            FROM custom_contexts x LEFT JOIN book_contexts b ON b.context_id=x.id
            LEFT JOIN context_meta n ON n.context_id=x.id LEFT JOIN books k ON k.id=b.book_id
            WHERE x.entry_source=? AND x.entry_id=? AND coalesce(json_extract(n.payload,'$._retired'),0)=0
            AND (b.book_id IS NOT NULL OR json_extract(n.payload,'$.owner_book') IS NULL)
            AND (CASE WHEN ? THEN b.book_id=? ELSE
                coalesce(k.study_mode,'recall')='recall' AND (? IS NULL OR b.book_id IS NULL OR b.book_id=?) END)''',
            (source, eid, recognition, book_id, book_id, book_id)))
        if not recognition and source == 'seed':
            rows.extend(conn.execute('SELECT * FROM lex.contexts WHERE entry_id=?', (eid,)))
        existing = [self._row_to_context(row, source) for row in rows if row['id'] != exclude]
        key = (lambda c: ' '.join(c.sentence.casefold().split())) if recognition else _context_key
        if any(key(other) == key(ctx) for other in existing):
            raise ValueError('例句与当前范围中的现有例句重复')
        if recognition and len(existing) >= 2:
            raise ValueError('每册每义项最多保留两条认读例句')

    def context_exists(self, context_id: str) -> bool:
        if not context_id:
            return False
        if self.seed_db_path.exists():
            with self._connect_seed(write=False) as sconn:
                if sconn.execute("SELECT 1 FROM contexts WHERE id = ?", (context_id,)).fetchone():
                    return True
        with self._connect_user(write=False) as uconn:
            return bool(
                uconn.execute("SELECT 1 FROM custom_contexts WHERE id = ?", (context_id,)).fetchone()
            )

    def add_synonym_whitelist(
        self, context_id: str, synonym: str, source: str = "user"
    ) -> None:
        cleaned = synonym.strip()
        if not cleaned:
            return
        with self._connect_user(write=True) as uconn:
            exists = uconn.execute(
                "SELECT 1 FROM synonym_whitelist WHERE context_id = ? AND LOWER(synonym) = LOWER(?)",
                (context_id, cleaned),
            ).fetchone()
            if exists:
                return
            uconn.execute(
                """
                INSERT OR IGNORE INTO synonym_whitelist (id, context_id, synonym, source, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (str(uuid.uuid4()), context_id, cleaned, source, utc_now_iso()),
            )

    # ------------------------------------------------------------------
    # Card Operations
    # ------------------------------------------------------------------

    def _row_to_card(self, row: sqlite3.Row) -> CardRecord:
        return CardRecord(
            card_id=row["card_id"],
            entry_source=row["entry_source"],
            entry_id=row["entry_id"],
            lang=row["lang"],
            card_type=row["card_type"],
            lifecycle_state=row["lifecycle_state"],
            resume_state=row["resume_state"],
            stage=row["stage"],
            unlocked_tier=row["unlocked_tier"],
            fsrs_version=row["fsrs_version"],
            fsrs_state=json.loads(row["fsrs_state_json"] or "{}"),
            due_at=row["due_at"],
            encoded_at=row["encoded_at"],
            encoded_after_reviews=row["encoded_after_reviews"],
            buried_until=row["buried_until"],
            lapses=row["lapses"],
            reps=row["reps"],
            last_context_id=row["last_context_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def get_card(self, card_id: str) -> CardRecord | None:
        with self._connect_user(write=False) as uconn:
            row = uconn.execute("SELECT * FROM cards WHERE card_id = ?", (card_id,)).fetchone()
            return self._row_to_card(row) if row else None

    def get_card_by_entry(
        self, entry_source: EntrySource, entry_id: str, card_type: CardType
    ) -> CardRecord | None:
        with self._connect_user(write=False) as uconn:
            row = uconn.execute(
                """
                SELECT * FROM cards
                WHERE entry_source = ? AND entry_id = ? AND card_type = ?
                """,
                (entry_source, entry_id, card_type),
            ).fetchone()
            return self._row_to_card(row) if row else None

    def get_sibling_cards(self, card: CardRecord) -> list[CardRecord]:
        with self._connect_user(write=False) as uconn:
            rows = uconn.execute(
                """
                SELECT * FROM cards
                WHERE entry_source = ? AND entry_id = ? AND card_id != ?
                """,
                (card.entry_source, card.entry_id, card.card_id),
            ).fetchall()
            return [self._row_to_card(r) for r in rows]

    def ensure_card(
        self,
        entry_source: EntrySource,
        entry_id: str,
        lang: str,
        card_type: CardType,
        lifecycle_state: LifecycleState = "active",
        due_at: str | None = None,
        *, connection: sqlite3.Connection | None = None,
    ) -> CardRecord:
        now = utc_now_iso()
        due_str = due_at or now
        with (nullcontext(connection) if connection is not None else self._connect_user(write=True)) as uconn:
            row = uconn.execute(
                """
                SELECT * FROM cards
                WHERE entry_source = ? AND entry_id = ? AND card_type = ?
                """,
                (entry_source, entry_id, card_type),
            ).fetchone()
            if row:
                return self._row_to_card(row)
            card_id = str(uuid.uuid4())
            fsrs_card = FSRSCard()
            fsrs_dict = fsrs_card.to_dict()
            fsrs_dict["due"] = due_str
            uconn.execute(
                """
                INSERT INTO cards (
                    card_id, entry_source, entry_id, lang, card_type,
                    lifecycle_state, stage, unlocked_tier, fsrs_version,
                    fsrs_state_json, due_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 1, 0, 'fsrs-6', ?, ?, ?, ?)
                """,
                (
                    card_id,
                    entry_source,
                    entry_id,
                    lang,
                    card_type,
                    lifecycle_state,
                    json.dumps(fsrs_dict),
                    due_str,
                    now,
                    now,
                ),
            )
            created = uconn.execute("SELECT * FROM cards WHERE card_id = ?", (card_id,)).fetchone()
            assert created is not None
            return self._row_to_card(created)

    def update_card(self, card: CardRecord, *, connection=None) -> None:
        card.updated_at = utc_now_iso()
        with (nullcontext(connection) if connection is not None else self._connect_user(write=True)) as uconn:
            uconn.execute(
                """
                UPDATE cards SET
                    lifecycle_state = ?,
                    resume_state = ?,
                    stage = ?,
                    unlocked_tier = ?,
                    fsrs_version = ?,
                    fsrs_state_json = ?,
                    due_at = ?,
                    encoded_at = ?,
                    encoded_after_reviews = ?,
                    buried_until = ?,
                    lapses = ?,
                    reps = ?,
                    last_context_id = ?,
                    updated_at = ?
                WHERE card_id = ?
                """,
                (
                    card.lifecycle_state,
                    card.resume_state,
                    card.stage,
                    card.unlocked_tier,
                    card.fsrs_version,
                    json.dumps(card.fsrs_state),
                    card.due_at,
                    card.encoded_at,
                    card.encoded_after_reviews,
                    card.buried_until,
                    card.lapses,
                    card.reps,
                    card.last_context_id,
                    card.updated_at,
                    card.card_id,
                ),
            )

    def list_cards(
        self,
        langs: list[str] | None = None,
        lifecycle_states: list[str] | None = None,
    ) -> list[CardRecord]:
        with self._connect_user(write=False) as uconn:
            clauses: list[str] = []
            params: list[Any] = []
            if langs:
                ph = ",".join("?" for _ in langs)
                clauses.append(f"lang IN ({ph})")
                params.extend(langs)
            if lifecycle_states:
                ph = ",".join("?" for _ in lifecycle_states)
                clauses.append(f"lifecycle_state IN ({ph})")
                params.extend(lifecycle_states)
            q = "SELECT * FROM cards"
            if clauses:
                q += " WHERE " + " AND ".join(clauses)
            q += " ORDER BY due_at ASC, created_at ASC"
            return [self._row_to_card(r) for r in uconn.execute(q, params).fetchall()]

    def increment_encoded_counters(
        self, exclude_card_id: str, lang: str | None = None
    ) -> None:
        with self._connect_user(write=True) as uconn:
            if lang:
                uconn.execute(
                    """
                    UPDATE cards
                    SET encoded_after_reviews = encoded_after_reviews + 1,
                        updated_at = ?
                    WHERE lifecycle_state = 'encoded_pending_first_test'
                      AND card_id != ?
                      AND lang = ?
                    """,
                    (utc_now_iso(), exclude_card_id, lang),
                )
            else:
                uconn.execute(
                    """
                    UPDATE cards
                    SET encoded_after_reviews = encoded_after_reviews + 1,
                        updated_at = ?
                    WHERE lifecycle_state = 'encoded_pending_first_test'
                      AND card_id != ?
                    """,
                    (utc_now_iso(), exclude_card_id),
                )

    def count_new_encoded_today(self, local_day_start_utc: str, lang: str) -> int:
        with self._connect_user(write=False) as uconn:
            row = uconn.execute(
                """
                SELECT COUNT(*) AS cnt FROM (
                    SELECT card_id FROM cards WHERE lang=? AND card_type='concept_recall' AND encoded_at>=?
                    UNION
                    SELECT e.card_id FROM study_events e JOIN cards c ON c.card_id=e.card_id
                    WHERE e.lang=? AND e.kind='encoded' AND e.occurred>=? AND c.encoded_at IS NULL
                )
                """,
                (lang, local_day_start_utc, lang, local_day_start_utc),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    # ------------------------------------------------------------------
    # Review Logs & Stats
    # ------------------------------------------------------------------

    def insert_review_log(self, log: dict[str, Any], *, card: CardRecord | None = None) -> str:
        log_id = log.get("id") or str(uuid.uuid4())
        with self._connect_user(write=True) as uconn:
            if card is not None:
                self.update_card(card, connection=uconn)
            uconn.execute(
                """
                INSERT INTO review_logs (
                    id, card_id, context_id, reviewed_at, card_type, stage,
                    hint_level, user_input, verdict, rating, overridden,
                    ttfk_ms, active_duration_ms, was_idle, error_tags_json,
                    prev_fsrs_state_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    log_id,
                    log["card_id"],
                    log.get("context_id"),
                    log.get("reviewed_at") or utc_now_iso(),
                    log["card_type"],
                    int(log["stage"]),
                    int(log.get("hint_level", 0)),
                    log.get("user_input", ""),
                    log["verdict"],
                    int(log["rating"]),
                    int(log.get("overridden", 0)),
                    log.get("ttfk_ms"),
                    log.get("active_duration_ms"),
                    int(bool(log.get("was_idle", False))),
                    json.dumps(log.get("error_tags", []), ensure_ascii=False),
                    json.dumps(log.get("prev_fsrs_state")) if log.get("prev_fsrs_state") is not None else None,
                ),
            )
            if log.get('evidence'):
                uconn.execute('INSERT INTO recall_evidence VALUES (?,?)', (log_id, json.dumps(log['evidence'])))
        return log_id

    def get_review_log(self, log_id: str) -> dict[str, Any] | None:
        with self._connect_user(write=False) as uconn:
            row = uconn.execute('''SELECT r.*, e.payload FROM review_logs r LEFT JOIN recall_evidence e
                                   ON r.id=e.log_id WHERE r.id=?''', (log_id,)).fetchone()
            if not row:
                return None
            data = dict(row)
            data['evidence'] = _safe_json_dict(data.pop('payload'))
            data["error_tags"] = json.loads(data.pop("error_tags_json") or "[]")
            prev_raw = data.pop("prev_fsrs_state_json")
            data["prev_fsrs_state"] = json.loads(prev_raw) if prev_raw else None
            return data

    def get_latest_review_log_for_card(self, card_id: str) -> dict[str, Any] | None:
        with self._connect_user(write=False) as uconn:
            row = uconn.execute(
                '''SELECT r.*, e.payload FROM review_logs r LEFT JOIN recall_evidence e ON r.id=e.log_id
                   WHERE r.card_id=? ORDER BY r.reviewed_at DESC, r.rowid DESC LIMIT 1''',
                (card_id,),
            ).fetchone()
            if not row:
                return None
            data = dict(row)
            data['evidence'] = _safe_json_dict(data.pop('payload'))
            data["error_tags"] = _safe_json_list(data.pop("error_tags_json"))
            prev_raw = data.pop("prev_fsrs_state_json")
            data["prev_fsrs_state"] = _safe_json_dict(prev_raw) if prev_raw else None
            return data

    def update_review_log_override(self, log_id: str, new_rating: int, card: CardRecord, evidence: dict) -> None:
        with self._connect_user(write=True) as uconn:
            self.update_card(card, connection=uconn)
            uconn.execute(
                "UPDATE review_logs SET rating = ?, stage = ?, overridden = 1 WHERE id = ?",
                (int(new_rating), card.stage, log_id),
            )
            if evidence:
                uconn.execute('UPDATE recall_evidence SET payload=? WHERE log_id=?', (json.dumps(evidence), log_id))

    def count_reviews_today(self, local_date_prefix: str, lang: str | None = None) -> int:
        with self._connect_user(write=False) as uconn:
            if lang:
                row = uconn.execute(
                    """
                    SELECT COUNT(*) AS cnt
                    FROM review_logs rl
                    JOIN cards c ON rl.card_id = c.card_id
                    WHERE rl.reviewed_at >= ? AND c.lang = ?
                    """,
                    (local_date_prefix, lang),
                ).fetchone()
            else:
                row = uconn.execute(
                    "SELECT COUNT(*) AS cnt FROM review_logs WHERE reviewed_at >= ?",
                    (local_date_prefix,),
                ).fetchone()
            return int(row["cnt"]) if row else 0

    def get_error_tag_stats(self, limit: int = 12, lang: str | None = None) -> list[dict[str, Any]]:
        counts: dict[str, int] = {}
        with self._connect_user(write=False) as uconn:
            if lang:
                rows = uconn.execute(
                    """
                    SELECT rl.error_tags_json
                    FROM review_logs rl
                    JOIN cards c ON rl.card_id = c.card_id
                    WHERE rl.error_tags_json != '[]' AND c.lang = ?
                    """,
                    (lang,),
                ).fetchall()
            else:
                rows = uconn.execute(
                    "SELECT error_tags_json FROM review_logs WHERE error_tags_json != '[]'"
                ).fetchall()
            for r in rows:
                for tag in json.loads(r["error_tags_json"] or "[]"):
                    counts[tag] = counts.get(tag, 0) + 1
        ranked = sorted(counts.items(), key=lambda x: x[1], reverse=True)[:limit]
        return [{"tag": k, "count": v} for k, v in ranked]

    # ------------------------------------------------------------------
    # Settings & Backup
    # ------------------------------------------------------------------

    def get_settings(self) -> AppSettings:
        defaults = AppSettings().model_dump()
        with self._connect_user(write=False) as uconn:
            rows = uconn.execute("SELECT key, value_json FROM settings").fetchall()
            for r in rows:
                if r["key"] in defaults:
                    try:
                        defaults[r["key"]] = json.loads(r["value_json"])
                    except json.JSONDecodeError:
                        pass
        return AppSettings(**defaults)

    def save_settings(self, settings: AppSettings) -> AppSettings:
        self.save_setting_values(settings.model_dump())
        return settings

    def save_setting_values(self, values: dict[str, Any]) -> None:
        with self._connect_user(write=True) as uconn:
            uconn.executemany(
                "INSERT OR REPLACE INTO settings(key, value_json) VALUES(?, ?)",
                ((key, json.dumps(value, ensure_ascii=False)) for key, value in values.items()),
            )

    def export_user_backup(self) -> dict[str, Any]:
        """Export full user data as JSON while stripping secrets (API keys)."""
        settings = self.get_settings().model_dump()
        settings["ai_api_key"] = ""
        settings['proxy_url'] = ''
        from app.core.migrations import SCHEMA_VERSION
        with self._connect_user(write=False) as uconn:
            uconn.execute('BEGIN')
            return {
                "exported_at": utc_now_iso(),
                "schema_version": SCHEMA_VERSION,
                **{table: [dict(r) for r in uconn.execute(f'SELECT * FROM {table}')]
                    for table in ('lemmas','sense_index','sense_aliases','context_meta','book_meta','import_batches',
                                  'recall_evidence','study_runtime','study_turns','study_receipts','study_events')},
                "books": [dict(r) for r in uconn.execute("SELECT * FROM books")],
                "book_entries": [dict(r) for r in uconn.execute("SELECT * FROM book_entries")],
                "book_contexts": [dict(r) for r in uconn.execute("SELECT * FROM book_contexts")],
                "settings": settings,
                "custom_entries": [dict(r) for r in uconn.execute("SELECT * FROM custom_entries").fetchall()],
                "custom_contexts": [dict(r) for r in uconn.execute("SELECT * FROM custom_contexts").fetchall()],
                "cards": [dict(r) for r in uconn.execute("SELECT * FROM cards").fetchall()],
                "review_logs": [dict(r) for r in uconn.execute("SELECT * FROM review_logs").fetchall()],
                "synonym_whitelist": [dict(r) for r in uconn.execute("SELECT * FROM synonym_whitelist").fetchall()],
            }
