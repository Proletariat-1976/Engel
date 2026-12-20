"""Real SQLite files, all under pytest's isolated temporary directory."""
from contextlib import closing
import json
import sqlite3

import pytest

from app.core import migrations
from app.core.database import DatabaseManager


def _seeds(db, *ids):
    db.seeds_dir.mkdir(exist_ok=True)
    items = [dict(id=eid, lang='en', headword='bank', gloss_zh='银行', contexts=[
        dict(id=f'{eid}-ctx', sentence='The ___ is open.', target_form='bank')]) for eid in ids]
    (db.seeds_dir / 'test.json').write_text(json.dumps(items), encoding='utf-8')


def _legacy(tmp_path, version):
    db = DatabaseManager(tmp_path / 'old #seed.db', tmp_path / 'old #user.db', tmp_path / 'seeds')
    _seeds(db, 'old')
    db.init_all()
    assert not (tmp_path / 'backups').exists()
    with db._connect_user(write=True) as conn:
        conn.executescript('''
            DROP TABLE sense_aliases; DROP TABLE sense_index; DROP TABLE lemmas;
            DROP TABLE context_meta; DROP TABLE book_meta; DROP TABLE import_batches;
            INSERT INTO custom_entries(id,lang,headword,gloss_zh,created_at,updated_at)
                VALUES('personal','en','  ＢＡＮＫ ','河岸','t','t');
            UPDATE cards SET reps=7, last_context_id='old-ctx', lifecycle_state='suspended';
            INSERT INTO review_logs(id,card_id,context_id,reviewed_at,card_type,stage,hint_level,
                                    user_input,verdict,rating,prev_fsrs_state_json)
                SELECT 'log',card_id,last_context_id,'t',card_type,stage,1,'bank','exact',3,fsrs_state_json FROM cards;
            INSERT INTO cards(card_id,entry_source,entry_id,lang,card_type,fsrs_state_json,created_at,updated_at)
                VALUES('unreviewed','seed','old','en','form_drill','{}','t','t');
        ''')
        if version == 2:
            conn.executescript('''
                DROP TABLE book_contexts; DROP TABLE book_entries; DROP TABLE books;
                DELETE FROM schema_meta WHERE key='books_initialized';
                ALTER TABLE cards DROP COLUMN resume_state;
            ''')
        else:
            conn.execute("UPDATE books SET enabled=0, level='A2' WHERE id='seed_en'")
        conn.execute("UPDATE schema_meta SET value=? WHERE key='version'", (str(version),))
    return db


def _version(conn):
    return conn.execute("SELECT value FROM schema_meta WHERE key='version'").fetchone()[0]


@pytest.mark.parametrize('version', [2, 3])
def test_upgrade_backup_preserves_snapshot_and_joins_normalized_senses(tmp_path, version):
    db = _legacy(tmp_path, version)
    _seeds(db, 'new')
    with db._connect_user(write=True) as writer:
        # Keep committed changes in WAL until after the snapshot is taken.
        writer.execute("UPDATE cards SET reps=8 WHERE entry_id='old' AND card_type='concept_recall'")
        writer.commit()
        db.init_all()
    backup, = (tmp_path / 'backups').glob('*.db')
    with closing(sqlite3.connect(backup)) as old, db._connect_user() as conn:
        assert old.execute('PRAGMA integrity_check').fetchone() == ('ok',)
        assert _version(old) == str(version) and _version(conn) == '7'
        assert not old.execute("SELECT 1 FROM sqlite_master WHERE name='sense_index'").fetchone()
        assert old.execute('SELECT max(reps) FROM cards').fetchone()[0] == 8
        columns = ','.join(r[1] for r in old.execute('PRAGMA table_info(cards)'))
        query = f"SELECT {columns} FROM cards WHERE entry_id='old' ORDER BY card_id"
        assert old.execute(query).fetchall() == [tuple(r) for r in conn.execute(query)]
        assert old.execute('SELECT * FROM review_logs').fetchall() == [tuple(r) for r in conn.execute('SELECT * FROM review_logs')]
        assert not conn.execute('PRAGMA foreign_key_check').fetchall()
        assert conn.execute('SELECT count(*) FROM cards').fetchone()[0] == 3
        if version == 2:
            assert conn.execute("SELECT 1 FROM book_entries WHERE book_id='personal_en' AND entry_id='personal'").fetchone()
        else:
            assert not conn.execute("SELECT 1 FROM book_entries WHERE entry_id='personal'").fetchone()
            assert tuple(conn.execute("SELECT enabled,level FROM books WHERE id='seed_en'").fetchone()) == (0, 'A2')
        identities = dict(conn.execute('SELECT sense_uid,lemma_uid FROM sense_index'))
        assert set(identities) == {'seed:old', 'seed:new', 'custom:personal'}
        assert len(set(identities.values())) == 1
    with db._connect_seed() as seed:
        assert seed.execute("SELECT sentence FROM contexts WHERE id='old-ctx'").fetchone()[0] == 'The ___ is open.'
    db.init_all()
    assert list((tmp_path / 'backups').glob('*.db')) == [backup]
    with db._connect_user() as conn:
        assert dict(conn.execute('SELECT sense_uid,lemma_uid FROM sense_index')) == identities


def test_registration_keeps_uids_metadata_and_language_boundaries(tmp_path):
    db = DatabaseManager(seeds_dir=tmp_path / 'empty')
    db.init_all()
    with db._connect_user(write=True) as conn:
        register = migrations.register
        assert register(conn, 'custom', 'a', 'en', 'bank', 'ext', 'lemma') == ('lemma', 'ext')
        conn.execute("UPDATE sense_index SET payload=?", ('{"source":"book"}',))
        conn.execute("INSERT INTO sense_aliases VALUES ('alias','ext')")
        assert register(conn, 'custom', 'a', 'en', 'bank', 'other', 'other') == ('lemma', 'ext')
        assert register(conn, 'custom', 'b', 'en', ' Bank ', lemma_uid='other') == ('lemma', 'custom:b')
        assert register(conn, 'custom', 'c', 'de', 'Bank')[0] != 'lemma'
        assert conn.execute("SELECT payload FROM sense_index WHERE sense_uid='ext'").fetchone()[0] == '{"source":"book"}'
        assert conn.execute("SELECT sense_uid FROM sense_aliases").fetchone()[0] == 'ext'
        conn.execute("DELETE FROM sense_index WHERE sense_uid='ext'")
        assert not conn.execute('SELECT 1 FROM sense_aliases').fetchone()


def test_v2_with_preexisting_v4_tables_preserves_ids_and_payloads(tmp_path):
    db = DatabaseManager(seeds_dir=tmp_path / 'seeds')
    _seeds(db, 'old')
    db.init_all()
    with db._connect_user(write=True) as conn:
        conn.execute("UPDATE sense_index SET payload=?", ('{"notes":"保留"}',))
        before = [tuple(r) for r in conn.execute('SELECT * FROM sense_index')]
        conn.executescript('''
            DROP TABLE book_contexts; DROP TABLE book_entries; DROP TABLE books;
            DELETE FROM schema_meta WHERE key='books_initialized';
            UPDATE schema_meta SET value='2' WHERE key='version';
            ALTER TABLE cards DROP COLUMN resume_state;
        ''')
    db.init_all()
    with db._connect_user() as conn:
        assert _version(conn) == '7'
        assert [tuple(r) for r in conn.execute('SELECT * FROM sense_index')] == before
        assert not conn.execute('PRAGMA foreign_key_check').fetchall()


def test_v4_seed_refresh_preserves_a_removed_example_and_adds_new_sense(tmp_path):
    db = _legacy(tmp_path, 3)
    db.init_all()
    with db._connect_user() as conn:
        uid = conn.execute("SELECT lemma_uid FROM sense_index WHERE sense_uid='seed:old'").fetchone()[0]
    _seeds(db, 'old', 'new')
    path = db.seeds_dir / 'test.json'
    items = json.loads(path.read_text(encoding='utf-8'))
    items[0]['contexts'] = []
    path.write_text(json.dumps(items), encoding='utf-8')
    db.init_all()
    with db._connect_seed() as seed:
        assert seed.execute("SELECT entry_id FROM contexts WHERE id='old-ctx'").fetchone()[0] == 'old'
    with db._connect_user() as conn:
        assert dict(conn.execute("SELECT sense_uid,lemma_uid FROM sense_index WHERE entry_source='seed'")) == {
            'seed:old': uid, 'seed:new': uid,
        }
    assert len(list((tmp_path / 'backups').glob('*.db'))) == 1


def test_v4_to_v5_preserves_existing_grading_and_takes_one_backup(tmp_path):
    from app.core.session import SessionManager
    db=DatabaseManager(tmp_path/'seed.db',tmp_path/'user.db',tmp_path/'seeds')
    _seeds(db,'old');db.init_all()
    cid=db.list_cards()[0].card_id
    result=SessionManager(db).submit_answer(cid,'old-ctx','cloze',['bank'])
    before=db.get_review_log(result['log_id'])
    with db._connect_user(write=True) as conn:
        for name in ('study_events','study_turns','study_receipts','study_runtime'):
            conn.execute(f'DROP TABLE {name}')
        conn.execute("UPDATE schema_meta SET value='4' WHERE key='version'")
    db.init_all();db.init_all()
    assert db.get_review_log(result['log_id'])==before
    assert db.get_card(cid).reps==1 and not db.export_user_backup()['study_events']
    assert len(list((tmp_path/'backups').glob('*.v4-*.db')))==1


def test_failed_upgrade_rolls_back_schema_seed_and_cards(tmp_path, monkeypatch):
    db = _legacy(tmp_path, 2)
    _seeds(db, 'new')
    register = migrations.register

    def fail_after_seed_updates(conn, source, *args, **kw):
        if source == 'custom':
            raise RuntimeError('migration interrupted')
        return register(conn, source, *args, **kw)

    monkeypatch.setattr(migrations, 'register', fail_after_seed_updates)
    with pytest.raises(RuntimeError, match='migration interrupted'):
        db.init_all()
    with db._connect_user() as conn:
        assert _version(conn) == '2'
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name IN ('books','sense_index')").fetchone()
        assert 'resume_state' not in {r[1] for r in conn.execute('PRAGMA table_info(cards)')}
        assert conn.execute('SELECT count(*) FROM cards').fetchone()[0] == 2
    with db._connect_seed() as seed:
        assert [r[0] for r in seed.execute('SELECT id FROM entries')] == ['old']
    assert len(list((tmp_path / 'backups').glob('*.db'))) == 1


def test_backup_failure_and_future_version_do_not_modify_either_database(tmp_path):
    db = _legacy(tmp_path, 3)
    _seeds(db, 'new')
    (tmp_path / 'backups').write_text('not a directory', encoding='utf-8')
    with pytest.raises(OSError):
        db.init_all()
    with db._connect_user(write=True) as conn:
        assert _version(conn) == '3'
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='sense_index'").fetchone()
        conn.execute("UPDATE schema_meta SET value='55' WHERE key='version'")
    with pytest.raises(ValueError, match='55'):
        db.init_all()
    with db._connect_user() as conn:
        assert _version(conn) == '55'
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='sense_index'").fetchone()
    with db._connect_seed() as seed:
        assert [r[0] for r in seed.execute('SELECT id FROM entries')] == ['old']
