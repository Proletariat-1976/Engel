"""Portable data-only snapshots of a single profile. Never execute or attach supplied SQL."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import zlib
from contextlib import ExitStack
from tempfile import SpooledTemporaryFile
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED

from app.core.catalog import extensions
from app.core.database import utc_now_iso
from app.core.migrations import SCHEMA_VERSION
from app.core.models import AppSettings
from app.core.relation_store import PORTABLE_TABLES
from app.core.root_store import TABLES as ROOT_TABLES
from app.core.training import encode

LIMIT = 512 << 20
MAX_EXPANDED = 2 << 30
MAX_LINE = 32 << 20
FORMAT = 'engel.profile/1'
LEGACY_FORMATS = frozenset({'vissarionovich.profile/1'})
SUPPORTED_SCHEMAS = frozenset({5, 6, 7})
PLACEMENT_TABLES = ('placement_runs', 'placement_items', 'placement_pending', 'placement_changes')
# Logical names and columns always come from this application and a local schema.
TABLES = {
    'user': ('schema_meta','settings','custom_entries','custom_contexts','cards','review_logs',
             'synonym_whitelist','books','book_entries','book_contexts','lemmas','sense_index',
             'sense_aliases','book_meta','context_meta','import_batches','recall_evidence',
             'study_runtime','study_turns','study_receipts','study_events', *PLACEMENT_TABLES),
    'seed': ('lexicon_meta','entries','contexts'),
    'dictionary': ('packs','senses'),
    'relations': PORTABLE_TABLES,
    'roots': ROOT_TABLES,
}


def connections(stack,db,writing=False):
    handles = {'user':stack.enter_context(db._connect_user(write=writing)),
               'seed':stack.enter_context(db._connect_seed(write=writing)),
               'dictionary':stack.enter_context(extensions(db)._connect()),
               'relations':stack.enter_context(db.relations._connect()),
               'roots':stack.enter_context(db.roots._connect())}
    for c in handles.values():
        c.execute('BEGIN IMMEDIATE' if writing else 'BEGIN')
        if writing:
            c.execute('PRAGMA defer_foreign_keys=ON')
        else:
            c.execute('SELECT count(*) FROM sqlite_master').fetchone()
    return handles


def columns(c,table):
    return sorted(r[1] for r in c.execute(f'PRAGMA table_info({table})'))


def export(db):
    out = SpooledTemporaryFile(max_size=8<<20)
    try:
        with db._write_lock, ExitStack() as stack, ZipFile(out,'w',ZIP_DEFLATED) as z:
            handles = connections(stack,db)
            manifest = dict(format=FORMAT, schema=SCHEMA_VERSION, created=utc_now_iso(), files={})
            total = 0
            for group,tables in TABLES.items():
                conn = handles[group]
                for table in tables:
                    name = f'{group}/{table}.jsonl'
                    digest = hashlib.sha256()
                    cols = columns(conn,table)
                    query = f'SELECT {",".join(cols)} FROM {table} ORDER BY rowid'
                    count = 0
                    with z.open(name,'w') as member:
                        for row in conn.execute(query):
                            if table=='settings' and (row['key']=='proxy_url' or row['key'] not in AppSettings.model_fields):
                                continue
                            line = (encode(list(row))+'\n').encode()
                            total += len(line)
                            if len(line)>MAX_LINE or total>MAX_EXPANDED:
                                raise ValueError('学习档案过大，未生成截断的备份')
                            digest.update(line)
                            member.write(line)
                            count += 1
                    manifest['files'][name] = dict(columns=cols,count=count,sha256=digest.hexdigest())
            z.writestr('manifest.json',encode(manifest))
        if out.tell()>LIMIT:
            raise ValueError('压缩档案超过 512 MiB，未生成截断的备份')
        out.seek(0)
        return out
    except BaseException:
        out.close()
        raise


def _restore_tables(db,z):
    if ('manifest.json' not in z.namelist()
            or z.getinfo('manifest.json').file_size>1<<20
            or sum(i.file_size for i in z.infolist())>MAX_EXPANDED+(1<<20)
            or any(i.compress_type!=ZIP_DEFLATED or i.flag_bits&1 for i in z.infolist())):
        raise ValueError('文件清单不符合档案格式')
    meta = json.loads(z.read('manifest.json'))
    version = meta['schema']
    if meta['format'] not in {FORMAT, *LEGACY_FORMATS} or type(version) is not int or version not in (SUPPORTED_SCHEMAS | {SCHEMA_VERSION}):
        raise ValueError('不支持此档案版本或缺少数据')
    # Older archives lack all placement data. The network is likewise all or none.
    schema = TABLES.copy()
    if version < 7:
        schema['user'] = tuple(t for t in schema['user'] if t not in PLACEMENT_TABLES)
    if not any(n.startswith('relations/') for n in z.namelist()):
        del schema['relations']
    if not any(n.startswith('roots/') for n in z.namelist()):
        del schema['roots']
    expected = {f'{g}/{t}.jsonl' for g,tables in schema.items() for t in tables}
    if (len(z.infolist())!=len(expected)+1 or set(z.namelist())!=expected|{'manifest.json'}
            or set(meta['files'])!=expected):
        raise ValueError('不支持此档案版本或缺少数据')
    with ExitStack() as stack:
        handles = connections(stack,db,writing=True)
        for group,tables in schema.items():
            conn = handles[group]
            # Only run inside the freshly built, unpublished staging profile.
            for table in reversed(tables):
                conn.execute(f'DELETE FROM {table}')
            for table in tables:
                name = f'{group}/{table}.jsonl'
                info = meta['files'][name]
                cols = columns(conn,table)
                if version == 5 and table == 'books':
                    # Pre-recognition books use the new columns' local defaults.
                    cols = [c for c in cols if c not in ('study_mode', 'uninstalled', 'portable_uid')]
                if cols!=info['columns']:
                    raise ValueError('档案字段与本版不匹配')
                insert = f'INSERT INTO {table}({",".join(cols)}) VALUES ({",".join("?" for _ in cols)})'
                count = 0
                digest = hashlib.sha256()
                with z.open(name) as member:
                    while line := member.readline(MAX_LINE+1):
                        if len(line)>MAX_LINE:
                            raise ValueError('档案单条内容过大')
                        values = json.loads(line)
                        if not isinstance(values,list) or len(values)!=len(cols):
                            raise ValueError('数据列数错误')
                        if table in PLACEMENT_TABLES and (
                                not all(isinstance(v, str) and v.strip() for v in values)
                                or not isinstance(json.loads(values[cols.index('payload')]), dict)):
                            raise ValueError('水平测试记录格式不正确')
                        # Old backups contain a default-on online upgrade switch. Verify
                        # its bytes, but never interpret it as consent to Wikimedia.
                        if not (table=='settings' and values[0]=='audio_prefetch_online'):
                            if table=='settings' and (values[0]=='proxy_url' or values[0] not in AppSettings.model_fields):
                                raise ValueError('档案包含非便携配置')
                            conn.execute(insert,values)
                        digest.update(line)
                        count += 1
                if count!=info['count'] or digest.hexdigest()!=info['sha256']:
                    raise ValueError('数据校验不一致')
            if conn.execute('PRAGMA foreign_key_check').fetchone() or conn.execute('PRAGMA integrity_check').fetchone()[0]!='ok':
                raise ValueError('档案数据关联不完整')
        user = handles['user']
        marker = user.execute("SELECT value FROM schema_meta WHERE key='version'").fetchone()
        if not marker or marker[0]!=str(version):
            raise ValueError('版本标记不一致')
        # The staging database already has current DDL and defaults, including empty
        # placement tables. Do not back up a second copy during init_all().
        user.execute("UPDATE schema_meta SET value=? WHERE key='version'", (str(SCHEMA_VERSION),))
        if user.execute('SELECT 1 FROM review_logs r LEFT JOIN cards c USING(card_id) WHERE c.card_id IS NULL LIMIT 1').fetchone():
            raise ValueError('复习记录缺少卡片')
        if user.execute("SELECT 1 FROM cards c WHERE c.entry_source='custom' AND NOT EXISTS(SELECT 1 FROM custom_entries e WHERE e.id=c.entry_id AND e.lang=c.lang)").fetchone():
            raise ValueError('个人词条与卡片不匹配')
        seed = handles['seed']
        for row in user.execute("SELECT entry_id,lang FROM cards WHERE entry_source='seed'"):
            if not seed.execute('SELECT 1 FROM entries WHERE id=? AND lang=?',tuple(row)).fetchone():
                raise ValueError('内置词条与卡片不匹配')
        for row in user.execute('SELECT * FROM cards'):
            db._row_to_card(row)
        for table in ('study_events','study_runtime','study_turns','recall_evidence', *PLACEMENT_TABLES):
            if user.execute(f"SELECT 1 FROM {table} WHERE NOT json_valid(payload) LIMIT 1").fetchone():
                raise ValueError('学习记录格式不正确')
        for row in user.execute('SELECT card_id,question_id,payload FROM study_turns'):
            data = json.loads(row[2])
            if (data['card_id'],data['question_id'])!=tuple(row[:2]) or not data['submission_id']:
                raise ValueError('未完成题次不一致')


def restore(db,archive):
    """Only Profiles.create supplies db: a private directory discarded on any error."""
    from app.core.session import SessionManager
    try:
        with ZipFile(archive) as z:
            _restore_tables(db,z)
        db.init_all()  # Merge new built-ins, retaining old referenced content.
        db.get_settings()
        SessionManager(db)
    except (BadZipFile,sqlite3.Error,zlib.error,ValueError,TypeError,KeyError,IndexError,
            OverflowError,EOFError,RuntimeError,AttributeError) as exc:
        raise ValueError('档案无效、损坏或版本不兼容，未覆盖现有档案') from exc
