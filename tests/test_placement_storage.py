"""All database, archive and backup operations use isolated real profile files."""
import hashlib
import io
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from app.core import archive, migrations, placement_backup
from app.core.database import DatabaseManager


def profile(root):
    db = DatabaseManager(root / 'seed.db', root / '用户 #1.db', root / 'empty')
    db.init_all()
    return db


@pytest.fixture
def db(tmp_path):
    db = profile(tmp_path / 'source')
    db.create_custom_entry(dict(lang='en', headword='garden', gloss_zh='花园'))
    return db


def populate(db):
    cid = db.list_cards()[0].card_id
    with db.study_transaction() as conn:
        conn.execute("INSERT INTO placement_runs VALUES ('r','en','screening','active','2026-12-20','{}')")
        conn.execute("INSERT INTO placement_items VALUES ('r','q',?,?)", (cid, '{"usage_id":"default"}'))
        conn.execute("INSERT INTO placement_pending VALUES (?,'2026-12-27',?)", (cid, '{"run_id":"r"}'))
        conn.execute("INSERT INTO placement_changes VALUES ('r',?,?)", (cid, '{"before":{}}'))


def rows(db):
    with db._connect_user() as conn:
        return {t: [tuple(r) for r in conn.execute(f'SELECT * FROM {t}')] for t in archive.PLACEMENT_TABLES}


def test_upgrade_v6_is_atomic_and_repeatable(db):
    with db.study_transaction() as conn:
        for table in reversed(archive.PLACEMENT_TABLES):
            conn.execute(f'DROP TABLE {table}')
        conn.execute("UPDATE schema_meta SET value='6' WHERE key='version'")
    before = db.list_cards()
    db.init_all()
    populate(db)
    db.init_all()
    assert db.list_cards() == before and all(rows(db).values())
    backup, = (db.user_db_path.parent / 'backups').glob('*.v6-*.db')
    with closing(sqlite3.connect(backup)) as conn:
        assert not conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'placement_%'").fetchone()
    with db._connect_user() as conn:
        assert conn.execute("SELECT value FROM schema_meta WHERE key='version'").fetchone()[0] == '7'


def test_archive_round_trip_includes_placement(db, tmp_path):
    populate(db)
    other = profile(tmp_path / 'restored')
    with archive.export(db) as saved:
        archive.restore(other, saved)
    assert len(rows(other)) == 4 and rows(other) == rows(db)


def rewrite(db, *, version=7, network=True, omit=None, marker=None):
    """Recreate each released layout with matching hashes, or omit one table."""
    out = io.BytesIO()
    with archive.export(db) as saved, ZipFile(saved) as src, ZipFile(out, 'w', ZIP_DEFLATED) as dst:
        meta = json.loads(src.read('manifest.json'))
        meta['schema'] = version
        for name, info in list(meta['files'].items()):
            if (name == omit or (version < 7 and name.startswith('user/placement_'))
                    or (not network and name.startswith('relations/'))):
                del meta['files'][name]
                continue
            data = src.read(name)
            if name == 'user/schema_meta.jsonl' or (version == 5 and name == 'user/books.jsonl'):
                records = [dict(zip(info['columns'], json.loads(line))) for line in data.splitlines()]
                if name == 'user/schema_meta.jsonl':
                    next(r for r in records if r['key'] == 'version')['value'] = str(marker or version)
                else:
                    for column in ('study_mode', 'uninstalled', 'portable_uid'):
                        info['columns'].remove(column)
                data = b''.join((json.dumps([r[c] for c in info['columns']])+'\n').encode() for r in records)
                info['sha256'] = hashlib.sha256(data).hexdigest()
            dst.writestr(name, data)
        dst.writestr('manifest.json', json.dumps(meta))
    return out


@pytest.mark.parametrize('version,network', [(5, False), (5, True), (6, False), (6, True)])
def test_previous_archive_uses_empty_new_tables(db, tmp_path, version, network):
    other = profile(tmp_path / 'restored')
    archive.restore(other, rewrite(db, version=version, network=network))
    assert other.list_cards() == db.list_cards() and not any(rows(other).values())
    with other._connect_user() as conn:
        assert conn.execute("SELECT value FROM schema_meta WHERE key='version'").fetchone()[0] == str(migrations.SCHEMA_VERSION)
        assert tuple(conn.execute('SELECT study_mode,uninstalled,portable_uid FROM books LIMIT 1').fetchone()) == ('recall', 0, None)


@pytest.mark.parametrize('options', [dict(omit='user/placement_changes.jsonl'), dict(version=6, marker=7)])
def test_partial_or_mislabeled_archive_is_rejected(db, tmp_path, options):
    with pytest.raises(ValueError, match='档案无效'):
        archive.restore(profile(tmp_path / 'restored'), rewrite(db, **options))


@pytest.mark.parametrize('payload', ['[]', 'invalid', 'null'])
def test_malformed_placement_payload_is_rejected(db, tmp_path, payload):
    populate(db)
    with db.study_transaction() as conn:
        conn.execute('UPDATE placement_pending SET payload=?', (payload,))
    with archive.export(db) as saved, pytest.raises(ValueError, match='档案无效'):
        archive.restore(profile(tmp_path / 'restored'), saved)


def test_snapshot_in_write_transaction_copies_committed_wal_and_network(db):
    with db.relations._connect() as net:
        net.execute("INSERT INTO net_books VALUES ('local','src','1')")
    with db._connect_user(write=True) as writer:
        writer.execute('UPDATE cards SET reps=9')
        writer.commit()
        with db.study_transaction() as conn:
            path = Path(placement_backup.snapshot(db, '../../invalid\\..:id'))
            conn.execute('UPDATE cards SET reps=10')
    assert path.parent == db.user_db_path.parent.resolve() / 'backups'
    with closing(sqlite3.connect(path / 'user.db')) as copy:
        assert copy.execute('SELECT reps FROM cards').fetchone() == (9,)
    with closing(sqlite3.connect(path / 'relations.db')) as copy:
        assert copy.execute('SELECT * FROM net_books').fetchone() == ('local', 'src', '1')
    with db.study_transaction():
        assert Path(placement_backup.snapshot(db, '../../invalid\\..:id')) != path


def test_failed_second_copy_blocks_command_and_never_publishes_half_snapshot(db, tmp_path):
    db.relations_db_path = tmp_path / 'missing.db'
    with pytest.raises(sqlite3.Error), db.study_transaction() as conn:
        placement_backup.snapshot(db, 'r')
        conn.execute('UPDATE cards SET reps=42')
    assert not db.relations_db_path.exists()
    assert not list((db.user_db_path.parent / 'backups').iterdir())
    assert db.list_cards()[0].reps != 42
