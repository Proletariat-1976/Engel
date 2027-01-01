"""User schema upgrades. The caller owns the transaction, including seed sync."""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 7
USER_PROJECTION_TABLES = (
    'sense_index', 'sense_aliases', 'lemmas', 'book_entries',
    'book_contexts', 'context_meta', 'custom_entries', 'custom_contexts',
)


def _version(conn: sqlite3.Connection) -> int | None:
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not tables:
        return None
    if 'schema_meta' not in tables:
        return 0  # Early, unversioned installations.
    row = conn.execute("SELECT value FROM schema_meta WHERE key='version'").fetchone()
    version = int(row[0]) if row else 0
    if not 0 <= version <= SCHEMA_VERSION:
        raise ValueError(f'不支持用户数据库版本 {version}，当前支持至 {SCHEMA_VERSION}，请检查应用版本')
    return version


def _backup(path: Path, version: int) -> None:
    folder = path.parent / 'backups'
    folder.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    target = folder / f'{path.stem}.v{version}-{stamp}-{uuid.uuid4().hex[:8]}.db'
    partial = target.with_suffix('.partial')
    try:
        # The writer holds BEGIN IMMEDIATE. A second connection sees the last
        # committed snapshot (including WAL); backing up the writer would block.
        with (
            closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as src,
            closing(sqlite3.connect(partial)) as dest,
        ):
            src.backup(dest)
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)


def begin(conn: sqlite3.Connection, path: Path) -> int | None:
    """Reject newer files before any DDL, then serialize upgrades and snapshot once."""
    if _version(conn) in (None, SCHEMA_VERSION):
        # Don't change a legacy file's journal mode before its backup.
        conn.execute('PRAGMA journal_mode = WAL')
    conn.execute('BEGIN IMMEDIATE')
    version = _version(conn)
    if version is not None and version < SCHEMA_VERSION:
        _backup(path, version)
    return version


def execute_ddl(conn: sqlite3.Connection, statements: str) -> None:
    """Run simple static table/index DDL without executescript's implicit COMMIT."""
    for sql in statements.split(';'):
        if sql.strip():
            conn.execute(sql)


def create_tables(conn: sqlite3.Connection) -> None:
    execute_ddl(conn, '''
        CREATE TABLE IF NOT EXISTS books (
            id TEXT PRIMARY KEY, lang TEXT NOT NULL, title TEXT NOT NULL COLLATE NOCASE,
            kind TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, level TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT '', UNIQUE(lang,title));
        CREATE TABLE IF NOT EXISTS book_entries (
            book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
            entry_source TEXT NOT NULL, entry_id TEXT NOT NULL, level TEXT NOT NULL,
            PRIMARY KEY (book_id,entry_source,entry_id));
        CREATE INDEX IF NOT EXISTS idx_books_entry ON book_entries(entry_source,entry_id,book_id);
        CREATE TABLE IF NOT EXISTS book_contexts (
            context_id TEXT PRIMARY KEY REFERENCES custom_contexts(id) ON DELETE CASCADE,
            book_id TEXT NOT NULL, entry_source TEXT NOT NULL, entry_id TEXT NOT NULL,
            FOREIGN KEY(book_id,entry_source,entry_id) REFERENCES book_entries ON DELETE CASCADE);
        CREATE INDEX IF NOT EXISTS idx_context_book ON book_contexts(entry_source,entry_id,book_id);

        CREATE TABLE IF NOT EXISTS lemmas (
            lemma_uid TEXT PRIMARY KEY, lang TEXT, normalized TEXT, UNIQUE(lang,normalized));
        CREATE TABLE IF NOT EXISTS sense_index (
            entry_source TEXT, entry_id TEXT, lemma_uid TEXT REFERENCES lemmas,
            sense_uid TEXT UNIQUE, payload TEXT NOT NULL DEFAULT '{}',
            PRIMARY KEY(entry_source,entry_id));
        CREATE INDEX IF NOT EXISTS idx_sense_lemma ON sense_index(lemma_uid);
        CREATE TABLE IF NOT EXISTS sense_aliases (
            alias TEXT PRIMARY KEY, sense_uid TEXT REFERENCES sense_index(sense_uid) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS book_meta (
            book_id TEXT PRIMARY KEY REFERENCES books(id) ON DELETE CASCADE,
            payload TEXT NOT NULL DEFAULT '{}');
        CREATE TABLE IF NOT EXISTS context_meta (
            context_id TEXT PRIMARY KEY, payload TEXT NOT NULL DEFAULT '{}');
        CREATE TABLE IF NOT EXISTS import_batches (
            batch_id TEXT PRIMARY KEY, created_at TEXT, payload TEXT);
        CREATE TABLE IF NOT EXISTS study_runtime (
            slot INTEGER PRIMARY KEY CHECK(slot=1), payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS study_turns (
            card_id TEXT PRIMARY KEY REFERENCES cards ON DELETE CASCADE,
            question_id TEXT NOT NULL UNIQUE, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS study_receipts (
            submission_id TEXT PRIMARY KEY, card_id TEXT NOT NULL REFERENCES cards ON DELETE CASCADE,
            fingerprint TEXT NOT NULL, result TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_receipts_card ON study_receipts(card_id);
        CREATE TABLE IF NOT EXISTS study_events (
            seq INTEGER PRIMARY KEY, card_id TEXT NOT NULL REFERENCES cards ON DELETE CASCADE,
            lang TEXT NOT NULL, occurred TEXT NOT NULL, question_id TEXT, kind TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_events_card ON study_events(card_id);
        CREATE INDEX IF NOT EXISTS idx_events_attempt ON study_events(lang,kind,seq);

        CREATE TABLE IF NOT EXISTS placement_runs (
            id TEXT PRIMARY KEY, lang TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL,
            created_at TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_placement_runs ON placement_runs(lang,status,created_at);
        CREATE TABLE IF NOT EXISTS placement_items (
            run_id TEXT NOT NULL REFERENCES placement_runs(id) ON DELETE CASCADE,
            question_id TEXT NOT NULL, card_id TEXT NOT NULL, payload TEXT NOT NULL,
            PRIMARY KEY(run_id,question_id));
        CREATE INDEX IF NOT EXISTS idx_placement_items_card ON placement_items(card_id);
        CREATE TABLE IF NOT EXISTS placement_pending (
            card_id TEXT PRIMARY KEY REFERENCES cards(card_id) ON DELETE CASCADE,
            due_at TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_placement_due ON placement_pending(due_at);
        CREATE TABLE IF NOT EXISTS placement_changes (
            run_id TEXT NOT NULL REFERENCES placement_runs(id) ON DELETE CASCADE,
            card_id TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(run_id,card_id));
        CREATE TABLE IF NOT EXISTS projection_user_state (
            id INTEGER PRIMARY KEY CHECK(id=1),
            dirty INTEGER NOT NULL DEFAULT 1,
            token TEXT NOT NULL DEFAULT '');
    ''')
    conn.execute("INSERT OR IGNORE INTO projection_user_state(id, dirty, token) VALUES (1, 1, '')")
    for tbl in USER_PROJECTION_TABLES:
        for op, event in (('ins', 'INSERT'), ('upd', 'UPDATE'), ('del', 'DELETE')):
            conn.execute(f'''CREATE TRIGGER IF NOT EXISTS trg_user_proj_{op}_{tbl} AFTER {event} ON {tbl}
                WHEN (SELECT dirty FROM projection_user_state WHERE id=1)=0
                BEGIN
                    UPDATE projection_user_state SET dirty=1 WHERE id=1;
                END''')
    conn.execute('''CREATE TRIGGER IF NOT EXISTS trg_user_proj_upd_books_mode AFTER UPDATE OF study_mode ON books
        WHEN OLD.study_mode IS NOT NEW.study_mode
          AND (SELECT dirty FROM projection_user_state WHERE id=1)=0
        BEGIN
            UPDATE projection_user_state SET dirty=1 WHERE id=1;
        END''')
    cols = {row[1] for row in conn.execute('PRAGMA table_info(books)')}
    if 'study_mode' not in cols:
        conn.execute("ALTER TABLE books ADD COLUMN study_mode TEXT NOT NULL DEFAULT 'recall' CHECK(study_mode IN ('recall','recognition'))")
    if 'uninstalled' not in cols:
        conn.execute('ALTER TABLE books ADD COLUMN uninstalled INTEGER NOT NULL DEFAULT 0')
    if 'portable_uid' not in cols:
        conn.execute('ALTER TABLE books ADD COLUMN portable_uid TEXT')
    conn.execute('CREATE UNIQUE INDEX IF NOT EXISTS idx_books_portable ON books(lang,portable_uid) WHERE portable_uid IS NOT NULL')
    conn.execute("CREATE INDEX IF NOT EXISTS idx_recognition_card_queue ON cards(lang,lifecycle_state,due_at) WHERE card_type='recognition'")


def register(conn: sqlite3.Connection, source: str, entry_id: str, lang: str,
             headword: str, sense_uid: str = '', lemma_uid: str = '') -> tuple[str, str]:
    """Keep a sense's local identity and share its lemma, never its scheduling state."""
    from app.core.importer import _normalized

    existing = conn.execute('''SELECT lemma_uid,sense_uid FROM sense_index
                               WHERE entry_source=? AND entry_id=?''', (source, entry_id)).fetchone()
    if existing:
        return existing[0], existing[1]
    key = (lang, _normalized(headword))
    lemma = conn.execute('SELECT lemma_uid FROM lemmas WHERE lang=? AND normalized=?', key).fetchone()
    if lemma:
        lemma_uid = lemma[0]
    else:
        lemma_uid = lemma_uid or str(uuid.uuid4())
        conn.execute('INSERT INTO lemmas(lemma_uid,lang,normalized) VALUES (?,?,?)', (lemma_uid, *key))
    sense_uid = sense_uid or f'{source}:{entry_id}'
    conn.execute('''INSERT INTO sense_index(entry_source,entry_id,lemma_uid,sense_uid)
                    VALUES (?,?,?,?)''', (source, entry_id, lemma_uid, sense_uid))
    return lemma_uid, sense_uid


def stage_seed_references(conn: sqlite3.Connection, new_ids: list[str]) -> None:
    """Keep retired entries and referenced examples across a seed cache rebuild."""
    conn.execute('''CREATE TEMP TABLE referenced_contexts AS
        SELECT context_id AS id FROM review_logs WHERE context_id IS NOT NULL
        UNION SELECT json_extract(payload,'$.context_id') FROM study_turns
        UNION SELECT last_context_id FROM cards WHERE last_context_id IS NOT NULL
        UNION SELECT context_id FROM synonym_whitelist
        UNION SELECT context_id FROM context_meta''')
    conn.execute('''CREATE TEMP TABLE retired_entries AS SELECT * FROM seed.entries
        WHERE id NOT IN (SELECT value FROM json_each(?)) AND id IN (
            SELECT entry_id FROM cards WHERE entry_source='seed'
            UNION SELECT entry_id FROM book_entries WHERE entry_source='seed'
            UNION SELECT entry_id FROM custom_contexts WHERE entry_source='seed'
            UNION SELECT entry_id FROM sense_index WHERE entry_source='seed'
            UNION SELECT root_entry_id FROM custom_entries WHERE root_entry_id IS NOT NULL
            UNION SELECT root_entry_id FROM seed.entries WHERE root_entry_id IS NOT NULL
            UNION SELECT entry_id FROM seed.contexts WHERE id IN (SELECT id FROM referenced_contexts)
        )''', (json.dumps(new_ids),))
    conn.execute('''CREATE TEMP TABLE retained_contexts AS SELECT * FROM seed.contexts
        WHERE entry_id IN (SELECT id FROM retired_entries) OR id IN (SELECT id FROM referenced_contexts)''')


def restore_seed_references(conn: sqlite3.Connection) -> None:
    if conn.execute('''SELECT 1 FROM retained_contexts old JOIN seed.contexts new USING(id)
                       WHERE old.entry_id != new.entry_id LIMIT 1''').fetchone():
        raise ValueError('内置例句标识已被用于其他义项，无法安全更新')
    conn.execute('INSERT INTO seed.entries SELECT * FROM retired_entries')
    conn.execute('''INSERT INTO seed.contexts SELECT * FROM retained_contexts
                    WHERE id NOT IN (SELECT id FROM seed.contexts)''')
