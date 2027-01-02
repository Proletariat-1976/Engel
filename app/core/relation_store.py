"""Local, versioned lexical relationship network and conservative derivation.

The relation store is deliberately separate from both the immutable seed lexicon
and the user's scheduling database. V1 .vbook files remain valid; newer books
may carry a ``clusters`` array in their manifest.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any, Literal

RelationType = Literal['equiv', 'near', 'narrower_of', 'confusable']
LOCK_STATES = {'allow', 'deny', 'pin_note'}
HISTORY_STATES = {'confirmed_allow', 'confirmed_deny', 'unknown'}
PROJECTION_SALT = 'projection-3'
NET_WATCHED_TABLES = ('net_sources', 'net_edits', 'net_groups', 'net_checks', 'net_refs')


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def context_fingerprint(sentence: str, target_form: str, usage_id: str = '', *, sense_uid='', blank_answers=(),
                        subgroup_id='') -> str:
    """Stable example identity; edits deliberately produce a new fingerprint."""
    key = [usage_id, ' '.join(sentence.split()), ' '.join(target_form.split())]
    if sense_uid:
        key = [sense_uid, *key, list(blank_answers) or [target_form]]
    if subgroup_id:
        key.append(subgroup_id)
    return _digest(_json(key))


def answer_key(text):
    from app.plugins.base import strip_edge_punct
    # Unlike casefold(), lower() preserves the German ß/ss distinction.
    return strip_edge_punct(text.replace('...', ' ')).strip().lower()


def member_key(ref):
    if 'sense_uid' in ref:
        return _json([ref['sense_uid'], ref['usage_id']])
    return _json([ref['lang'], ref['headword'], ref['pos'], ref['external_gloss']])


def comparison_text(text, hidden):
    """Suppress a whole note rather than displaying a broken contrast."""
    if not isinstance(text,str):
        return ''
    return '' if any(re.search(r'(?<![a-zäöüß])'+re.escape(w)+r'(?![a-zäöüß])',text,re.I)
                     for w in hidden if w) else text


def validate_network(data: dict[str, Any], *, partial=False) -> dict[str, Any]:
    """Validate network records without interpreting semantic truth."""
    if not isinstance(data, dict) or not isinstance(data.get('clusters', []), list):
        raise ValueError('关系网 clusters 必须是数组')
    clusters = []
    seen: set[str] = set()
    family_ids = {str(x.get('cluster_id')): x.get('lang') for x in data.get('clusters', [])
                  if isinstance(x, dict) and x.get('kind') == 'Family'}
    for raw in data.get('clusters', []):
        if not isinstance(raw, dict):
            raise ValueError('关系组必须是对象')
        kind = raw.get('kind')
        if kind not in ('Family', 'Subgroup'):
            raise ValueError('关系组 kind 必须为 Family 或 Subgroup')
        cid = raw.get('cluster_id')
        if not isinstance(cid,str) or not cid.strip() or cid != cid.strip() or len(cid) > 256 or cid in seen:
            raise ValueError('关系组缺少稳定唯一的 cluster_id')
        seen.add(cid)
        lang = str(raw.get('lang') or '').strip().lower()
        if lang not in ('en', 'de'):
            raise ValueError('关系组 lang 仅支持 en/de')
        members = raw.get('members', [])
        if not isinstance(members, list) or not members:
            raise ValueError('关系组必须包含成员')
        if not isinstance(raw.get('condition',''),str) or (kind == 'Subgroup' and not raw.get('condition','').strip()):
            raise ValueError('可替换 Subgroup 必须声明共同适用 condition')
        if kind == 'Family' and (raw.get('condition') or raw.get('condition_rules')):
            raise ValueError('Family 仅展示，不接受判分 condition')
        rules = raw.get('condition_rules',{})
        if not isinstance(rules,dict) or not isinstance(rules.get('forbidden_left',[]),list):
            raise ValueError('condition_rules 必须是有效的条件对象')
        normalized_members = []
        keys = set()
        for member in members:
            if not isinstance(member, dict):
                raise ValueError('关系成员必须是对象')
            ref = member.get('member_ref')
            anchor = member.get('anchor')
            if not isinstance(ref,dict) or ref.get('lang',lang) != lang:
                raise ValueError('关系成员语种冲突')
            internal = 'sense_uid' in ref or 'usage_id' in ref
            required = ('sense_uid','usage_id') if internal else ('headword','pos','external_gloss')
            if not all(isinstance(ref.get(k),str) and ref[k].strip() and ref[k]==ref[k].strip() for k in required):
                raise ValueError('成员必须引用 sense_uid+usage_id 或提供书外词锚点')
            if internal and 'external_gloss' in ref:
                raise ValueError('书内外锚点不能混用')
            if internal and (len(ref['sense_uid'])>256 or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',ref['usage_id'])):
                raise ValueError('无效的 sense_uid 或 usage_id')
            if not internal:
                ref = {**ref, 'lang':lang}
            key = member_key(ref)
            if key in keys:
                raise ValueError('关系组成员重复')
            keys.add(key)
            if not all(isinstance(member.get(k,''),str) for k in ('headword','ipa','pos','cue_tag','profile','cefr_level')):
                raise ValueError('关系成员词头、特点及音标必须是文本')
            if not isinstance(ref.get('headword',''),str):
                raise ValueError('关系锚点词头必须是文本')
            if not isinstance(member.get('morphology',{}),dict) or not isinstance(member.get('morphology',{}).get('adjective_endings',{}),dict):
                raise ValueError('成员形态必须是对象')
            if anchor is not None and not isinstance(anchor, str):
                raise ValueError('member anchor 必须为文本')
            normalized_members.append({
                **{k:v for k,v in member.items() if k not in ('member_ref','profile','cue_tag','candidate_only')},
                'member_ref': ref,
                'profile': str(member.get('profile') or '').strip(),
                'cue_tag': str(member.get('cue_tag') or '').strip(),
            })
        parent = raw.get('family_id')
        if parent and (kind!='Subgroup' or not isinstance(parent,str) or parent==cid or
                       (not partial and family_ids.get(parent) != lang)):
            raise ValueError('Subgroup 引用未知 Family')
        rels = raw.get('relations', [])
        if not isinstance(rels, list):
            raise ValueError('relations 必须是数组')
        for record in [raw, *rels]:
            if not isinstance(record,dict) or any(type(record.get(k,False)) is not bool
                                                   for k in ('context_required','allow_bare')):
                raise ValueError('撤句限制必须使用布尔值')
            rules = record.get('condition_rules', {})
            if not isinstance(rules, dict) or any(
                key in rules and (not isinstance(rules[key], list) or not all(isinstance(s, str) and s.strip() for s in rules[key]))
                for key in ('only_sentences', 'bound_sentences', 'excluded_sentences')
            ) or not set(rules.get('bound_sentences', ())) <= set(rules.get('only_sentences', ())):
                raise ValueError('无效的题槽条件')
            for field in ('only_slots', 'skip_slots', 'skip_bare_for'):
                if field not in rules:
                    continue
                values = rules[field]
                anchors = {m.get('anchor') for m in normalized_members}
                if (lang != 'en' or kind != 'Subgroup' or record is raw or not isinstance(values, list)
                        or not all(isinstance(v, str) and (bool(v.strip()) and v in anchors if field == 'skip_bare_for'
                                   else re.fullmatch('[0-9a-f]{64}', v)) for v in values)):
                    raise ValueError('无效的英语用法对条件')
            if 'skip_slots' in rules and record.get('type') not in ('narrower_of', 'confusable'):
                raise ValueError('只有范围和易混关系可设置逐句豁免')
            if 'only_slots' in rules and record.get('type') not in ('near', 'equiv'):
                raise ValueError('只有近义和等义关系可设置逐句准入')
            if 'slot_forms' in rules:
                forms = rules['slot_forms']
                if ('only_slots' not in rules or not isinstance(forms, dict)
                        or not forms.keys() <= set(rules['only_slots'])
                        or any(not isinstance(words, list) or not words or not all(
                            isinstance(w, str) and w and answer_key(w) == w for w in words)
                            for words in forms.values())):
                    raise ValueError('无效的逐句候选词形')
        if 'explicit_only' in raw and (kind != 'Subgroup' or type(raw['explicit_only']) is not bool):
            raise ValueError('explicit_only 必须是可替换子组的布尔值')
        for rel in rels:
            if not isinstance(rel, dict) or rel.get('type') not in ('equiv', 'near', 'narrower_of', 'confusable'):
                raise ValueError('不支持的关系类型')
            if any(not isinstance(rel.get(k, ''), str) for k in ('profile_from', 'profile_to')):
                raise ValueError('用法对辨析必须为文本')
            if rel.get('type') == 'narrower_of' or {'from','to','profile_from','profile_to'} & rel.keys():
                if any(not isinstance(rel.get(k),str) or not rel[k].strip() for k in ('from','to')):
                    raise ValueError('有向关系必须指定 from/to')
        if type(raw.get('version',1)) is not int or not 1 <= raw.get('version',1) < 2**63:
            raise ValueError('关系版本必须为正整数')
        clusters.append({
            **raw, 'cluster_id': cid, 'kind': kind, 'lang': lang,
            'version': int(raw.get('version') or 1), 'members': normalized_members,
            'relations': rels,
        })
    return {'clusters': clusters}


# Only source data goes into a profile backup. The projection and slot checks
# are rebuilt against the destination profile's own sense/usage identities.
PORTABLE_TABLES = ('net_books', 'net_sources', 'net_edits', 'relation_locks', 'legacy_decisions', 'entry_baselines')


def _members(group):
    return {member_key(m['member_ref']): m for m in group['members']}


def _combine(parts):
    """Newest cluster revision wins ties on shared members, never by install order."""
    parts = sorted(parts, key=lambda p: (-p['version'], p['source_book_uid'], _json(p)))
    first = parts[0]
    members, edges = {}, {}
    for part in parts:
        # Older shared English copies can still carry the retired Family or
        # an all-to-all edge during a rolling upgrade. A revised explicit
        # group describes its entire membership and replaces that snapshot.
        if (first['lang']=='en' and first.get('explicit_only') and part['version'] < first['version']
                and (part['lang'],part['kind']) == (first['lang'],first['kind'])):
            continue
        if any(part.get(k) != first.get(k) for k in ('kind','lang','family_id')):
            raise ValueError('同一 cluster_id 的语种、层级或父组冲突')
        for key, member in _members(part).items():
            members.setdefault(key, member)
        for edge in part['relations']:
            endpoints = [edge.get('from'), edge.get('to')]
            edges.setdefault(_json(endpoints if all(endpoints) else edge), edge)
    return dict(first, members=list(members.values()), relations=list(edges.values()))


def _overlay(group, edit):
    if not edit:
        return group
    # Store member deltas rather than freezing the entire group when somebody
    # edits one profile. A local snapshot also survives removal of its last book.
    if not group:
        return edit['snapshot']
    result = {**group, **edit['fields']}
    members = _members(group)
    for key, patch in edit['members'].items():
        if patch is None:
            members.pop(key,None)
        elif key in members:
            members[key] = {**members[key], **patch}
        elif 'member_ref' in patch:
            # Only a member explicitly added by the user is a local source.
            # Editing a profile cannot keep a removed book's member alive.
            members[key] = _members(edit['snapshot'])[key]
    result['members'] = list(members.values())
    result['version'] = max(group['version'],edit['snapshot']['version'])
    return result


class RelationStore:
    """Independent store. A bound store joins the caller's SQLite transaction."""

    def __init__(self, path: Path, db=None):
        self.path = Path(path)
        self.db = db
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as c:
            c.executescript('''
                CREATE TABLE IF NOT EXISTS net_books(
                    local_id TEXT NOT NULL, source_uid TEXT NOT NULL, book_version TEXT NOT NULL,
                    PRIMARY KEY(local_id,source_uid));
                CREATE TABLE IF NOT EXISTS net_sources(
                    local_id TEXT NOT NULL, source_uid TEXT NOT NULL, book_version TEXT NOT NULL,
                    cluster_id TEXT NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY(local_id,source_uid,cluster_id));
                CREATE INDEX IF NOT EXISTS net_by_cluster ON net_sources(cluster_id);
                CREATE TABLE IF NOT EXISTS net_edits(cluster_id TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS net_groups(cluster_id TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS net_refs(
                    cluster_id TEXT NOT NULL, sense_uid TEXT NOT NULL, usage_id TEXT NOT NULL,
                    PRIMARY KEY(sense_uid,usage_id,cluster_id));
                CREATE INDEX IF NOT EXISTS net_by_ref ON net_refs(cluster_id);
                CREATE TABLE IF NOT EXISTS net_checks(
                    cluster_id TEXT NOT NULL, context_id TEXT NOT NULL, candidate_key TEXT NOT NULL,
                    context_fingerprint TEXT NOT NULL, candidate TEXT NOT NULL, verdict TEXT NOT NULL,
                    reason TEXT NOT NULL, PRIMARY KEY(cluster_id,context_id,candidate_key));
                CREATE INDEX IF NOT EXISTS net_by_context ON net_checks(context_id);
                CREATE TABLE IF NOT EXISTS relation_locks(
                    lock_id TEXT PRIMARY KEY, context_fingerprint TEXT NOT NULL, candidate TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('allow','deny','pin_note')),
                    note TEXT NOT NULL DEFAULT '', stale INTEGER NOT NULL DEFAULT 0,
                    source_book_uid TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(context_fingerprint,candidate,state));
                CREATE TABLE IF NOT EXISTS legacy_decisions(
                    context_fingerprint TEXT NOT NULL, candidate TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('confirmed_allow','confirmed_deny','unknown')),
                    source_book_uid TEXT NOT NULL DEFAULT '', PRIMARY KEY(context_fingerprint,candidate));
                CREATE TABLE IF NOT EXISTS entry_baselines(
                    entry_key TEXT PRIMARY KEY, payload_hash TEXT NOT NULL, user_edited INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS projection_cache(id INTEGER PRIMARY KEY, digest TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS projection_state(
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    dirty INTEGER NOT NULL DEFAULT 1,
                    token TEXT NOT NULL DEFAULT '',
                    salt TEXT NOT NULL DEFAULT '',
                    seed_digest TEXT NOT NULL DEFAULT ''
                );
            ''')
            c.execute("INSERT OR IGNORE INTO projection_state(id, dirty, token, salt, seed_digest) VALUES (1, 1, '', '', '')")
            for tbl in NET_WATCHED_TABLES:
                for op, event in (('ins', 'INSERT'), ('upd', 'UPDATE'), ('del', 'DELETE')):
                    c.execute(f'''CREATE TRIGGER IF NOT EXISTS trg_net_proj_{op}_{tbl} AFTER {event} ON {tbl}
                        WHEN (SELECT dirty FROM projection_state WHERE id=1)=0
                        BEGIN
                            UPDATE projection_state SET dirty=1 WHERE id=1;
                        END''')

    @contextmanager
    def _connect(self):
        c = sqlite3.connect(self.path, timeout=10)
        c.row_factory = sqlite3.Row
        try:
            with c:
                yield c
        finally:
            c.close()

    def attach(self, conn):
        if not self.db:
            return  # standalone tests and authoring: the network is already main
        names = {r[1] for r in conn.execute('PRAGMA database_list')}
        if 'network' not in names:
            conn.execute('ATTACH DATABASE ? AS network', (self.path.resolve().as_uri(),))
        if 'lex' not in names:
            from app.core.catalog import _attach
            _attach(self.db,conn)

    @contextmanager
    def writing(self, conn=None):
        if conn is not None:
            self.attach(conn)
            yield conn
        elif self.db:
            with self.db._connect_user(write=True) as c:
                self.attach(c)
                if not c.in_transaction:
                    c.execute('BEGIN IMMEDIATE')
                yield c
        else:
            with self._connect() as c:
                c.execute('BEGIN IMMEDIATE')
                yield c

    def _resolve(self, c, item, *, strict=False, cache=None, package_uids=None, deferred=None):
        """Bare UIDs stay dormant. Complete lexical snapshots may grade, never become cards."""
        from app.core.catalog import _resolve_uid
        from app.core.importer import _normalized
        from app.core.relation_sync import local_entry
        result, keys = [], set()
        for m in item['members']:
            ref = m['member_ref']
            if not self.db or 'sense_uid' not in ref:
                result.append(m)
                continue
            uid = ref['sense_uid']
            if cache is not None and uid in cache:
                row,entry = cache[uid]
            else:
                row = _resolve_uid(c,uid)
                entry = local_entry(self.db,c,row['sense_uid']) if row else None
                if cache is not None:
                    cache[uid] = row,entry
            if not entry:
                if strict:
                    result.append(m)  # retained only in the source snapshot
                elif m.get('headword') and m.get('pos') and (m.get('profile') or m.get('ipa')):
                    result.append(dict(m,candidate_only=True))
                continue
            usage = ref['usage_id']
            usages = {u['id']:u for u in entry.extra_fields.get('usages',[])}
            label = ref.get('headword') or m.get('headword')
            if entry.lang != item['lang'] or (label and _normalized(label) != row['normalized']):
                if strict:
                    raise ValueError(f'关系成员语种或词头冲突：{uid}')
                continue
            if usage not in (usages or {'default'}):
                if strict:
                    # A different edition of another book may lack this usage.
                    # Keep the exact source reference for refresh, never substitute a sibling.
                    if not package_uids or uid in package_uids or entry.sense_uid in package_uids:
                        raise ValueError(f'关系成员 usage_id 不存在：{uid}/{usage}')
                    deferred.add(entry.headword)
                    result.append(m)
                continue
            bound = dict(ref,sense_uid=entry.sense_uid)
            key = member_key(bound)
            if key in keys:
                raise ValueError('关系成员归并后重复')
            keys.add(key)
            if strict:
                result.append(dict(m,member_ref=bound))
            else:
                result.append(dict(m,member_ref=bound,headword=entry.headword,ipa=entry.ipa,
                                   gloss_zh=usages.get(usage,{}).get('gloss_zh',entry.gloss_zh),
                                   pos=usages.get(usage,{}).get('pos',entry.pos),
                                   morphology=entry.morphology,cefr_level=entry.cefr_level))
        return dict(item,members=result)

    def _materialize(self,c,cid,cache=None,contexts=None):
        parts = [json.loads(r[0]) for r in c.execute('SELECT payload FROM net_sources WHERE cluster_id=?',(cid,))]
        row = c.execute('SELECT payload FROM net_edits WHERE cluster_id=?',(cid,)).fetchone()
        edit = json.loads(row[0]) if row else None
        group = _overlay(_combine(parts) if parts else None,edit)
        for table in ('net_checks','net_refs','net_groups'):
            c.execute(f'DELETE FROM {table} WHERE cluster_id=?',(cid,))
        if not group or (self.db and not parts):
            # Keep the local patch privately for reinstalls; do not resurrect
            # a book's removed members from the pre-uninstall snapshot.
            return
        live = self._resolve(c,group,cache=cache)
        refs = [m['member_ref'] for m in group['members'] + live['members'] if 'sense_uid' in m['member_ref']]
        c.executemany('INSERT OR IGNORE INTO net_refs VALUES(?,?,?)',
                      ((cid,r['sense_uid'],r['usage_id']) for r in refs))
        if not live['members'] or (self.db and len(live['members'])<2 and len(group['members'])>1):
            return
        if len(live['members']) != len(group['members']) or edit:
            labels = {str(key).casefold() for m in live['members'] for key in
                      (m.get('anchor'),m.get('headword'),m['member_ref'].get('headword'),m['member_ref'].get('sense_uid')) if key}
            live['relations'] = [e for e in live['relations'] if all(
                not e.get(k) or str(e[k]).casefold() in labels for k in ('from','to'))]
        live['user_edited'] = bool(edit)
        c.execute('INSERT INTO net_groups VALUES(?,?)',(cid,_json(live)))
        if self.db and live['kind']=='Subgroup':
            from app.core.relation_sync import recheck
            recheck(self.db,c,live,contexts)

    def refresh(self,c,senses=(),clusters=(),*,cache=None):
        self.attach(c)
        affected = set(clusters)
        if senses:
            keys = set(senses)
            if self.db:
                keys.update(r[0] for r in c.execute('''SELECT alias FROM sense_aliases
                    WHERE sense_uid IN (SELECT value FROM json_each(?))''',(_json(list(keys)),)))
            affected.update(r[0] for r in c.execute('''SELECT DISTINCT cluster_id FROM net_refs
                WHERE sense_uid IN (SELECT value FROM json_each(?))''',(_json(list(keys)),)))
        cache = {} if cache is None else cache
        contexts = {}
        for cid in sorted(affected):
            self._materialize(c,cid,cache,contexts)

    @staticmethod
    def _projection_digest(c):
        # Reuse only a complete, unchanged projection, never a restored source-only
        # archive. Bump PROJECTION_SALT when form projection or binding semantics change.
        digest = hashlib.sha256(PROJECTION_SALT.encode())
        for table in ('net_sources','net_edits','net_groups','net_checks','net_refs','sense_index',
                      'sense_aliases','lemmas','book_entries','book_contexts','context_meta',
                      'custom_entries','custom_contexts','lex.entries','lex.contexts'):
            digest.update(table.encode())
            for row in c.execute(f'SELECT * FROM {table} ORDER BY rowid'):
                digest.update(repr(tuple(row)).encode())
        return digest.hexdigest()

    @staticmethod
    def _seed_digest(c) -> str:
        digest = hashlib.sha256(PROJECTION_SALT.encode())
        for table in ('lex.entries', 'lex.contexts'):
            digest.update(table.encode())
            for row in c.execute(f'SELECT * FROM {table} ORDER BY rowid'):
                digest.update(repr(tuple(row)).encode())
        return digest.hexdigest()

    def _is_clean(self, c) -> bool:
        if not self.db:
            return False
        net = c.execute('SELECT dirty, token, salt, seed_digest FROM network.projection_state WHERE id=1').fetchone()
        user = c.execute('SELECT dirty, token FROM main.projection_user_state WHERE id=1').fetchone()
        return bool(
            net and user
            and net['dirty'] == 0 and user['dirty'] == 0
            and net['token'] and net['token'] == user['token']
            and net['salt'] == PROJECTION_SALT
            and net['seed_digest'] == self._seed_digest(c)
        )

    def _mark_clean(self, c) -> None:
        if not self.db:
            return
        token = uuid.uuid4().hex
        seed_sig = self._seed_digest(c)
        c.execute(
            'UPDATE network.projection_state SET dirty=0, token=?, salt=?, seed_digest=? WHERE id=1',
            (token, PROJECTION_SALT, seed_sig),
        )
        c.execute('UPDATE main.projection_user_state SET dirty=0, token=? WHERE id=1', (token,))
        c.execute('DELETE FROM network.projection_cache WHERE id=1')

    @contextmanager
    def preserving_clean(self, conn):
        """Re-stamp projection state after an atomic incremental sync iff clean beforehand."""
        if not self.db:
            yield
            return
        self.attach(conn)
        clean = self._is_clean(conn)
        yield
        if clean:
            self._mark_clean(conn)

    def rebuild(self, *, force: bool = False):
        with self.writing() as c:
            if self.db and c.execute('''SELECT 1 FROM net_books n LEFT JOIN books b ON b.id=n.local_id
                    WHERE n.local_id!='' AND b.id IS NULL LIMIT 1''').fetchone():
                raise ValueError('关系来源与本地词书不匹配')
            if c.execute('''SELECT 1 FROM net_sources s LEFT JOIN net_books b USING(local_id,source_uid)
                            WHERE b.local_id IS NULL LIMIT 1''').fetchone():
                raise ValueError('关系组缺少来源')
            if not force and self.db:
                if self._is_clean(c):
                    return
                cacheable = bool(c.execute('SELECT 1 FROM net_sources LIMIT 1').fetchone())
                if cacheable:
                    st = c.execute('SELECT token FROM network.projection_state WHERE id=1').fetchone()
                    if st and not st[0]:
                        cached = c.execute('SELECT digest FROM network.projection_cache WHERE id=1').fetchone()
                        if cached and cached[0] == self._projection_digest(c):
                            self._mark_clean(c)
                            return
            for row in c.execute('SELECT cluster_id,source_uid,payload FROM net_sources'):
                part = validate_network({'clusters':[json.loads(row[2])]},partial=True)['clusters'][0]
                if (part['cluster_id'],part['source_book_uid']) != (row[0],row[1]):
                    raise ValueError('关系来源标识不一致')
            ids = [r[0] for r in c.execute('''SELECT cluster_id FROM net_sources UNION SELECT cluster_id FROM net_edits
                                             UNION SELECT cluster_id FROM net_refs UNION SELECT cluster_id FROM net_groups''')]
            self.refresh(c,clusters=ids)
            if self.db:
                self._mark_clean(c)

    def import_book(self, book_uid, version, clusters, *, local_id='', conn=None, touched=(), excluded=()):
        from app.core.exchange import _uid
        _uid(book_uid)
        valid = validate_network({'clusters':clusters})['clusters']
        with self.writing(conn) as c, (self.preserving_clean(c) if conn is None else nullcontext()):
            old_book = c.execute('SELECT book_version FROM net_books WHERE local_id=? AND source_uid=?',
                                 (local_id,book_uid)).fetchone()
            previous = dict(c.execute('SELECT cluster_id,payload FROM net_sources WHERE local_id=? AND source_uid=?',
                                      (local_id,book_uid)))
            if old_book and (valid or previous) and all(re.fullmatch(r'\d+(?:\.\d+)*',v) for v in (old_book[0],str(version))):
                def numeric(v):
                    return tuple(int(x) for x in re.sub(r'(\.0)+$','',str(v)).split('.'))
                if numeric(version) < numeric(old_book[0]):
                    raise ValueError('关系来源词书版本倒退')
            c.execute('INSERT OR REPLACE INTO net_books VALUES(?,?,?)',(local_id,book_uid,version))
            changed = set()
            protected = 0
            cache = {}
            package_uids = set(touched)
            deferred = set()
            skipped = {g['cluster_id'] for g in valid if any(
                m['member_ref'].get('sense_uid') in excluded for m in g['members'])}
            skipped.update(g['cluster_id'] for g in valid if g.get('family_id') in skipped)
            for g in valid:
                cid = g['cluster_id']
                if cid in skipped:
                    continue
                old = previous.pop(cid,None)
                resolved = self._resolve(c,dict(g,source_book_uid=book_uid),strict=True,cache=cache,
                                         package_uids=package_uids,deferred=deferred)
                payload = _json(resolved)
                if old == payload:
                    continue
                if old:
                    old_group = json.loads(old)
                    if old_group['version'] > g['version']:
                        raise ValueError(f'关系组版本倒退：{cid}')
                    if any(old_group.get(k)!=g.get(k) for k in ('lang','kind')):
                        raise ValueError(f'关系组身份冲突：{cid}')
                if c.execute('SELECT 1 FROM net_edits WHERE cluster_id=?',(cid,)).fetchone():
                    protected += 1
                c.execute('INSERT OR REPLACE INTO net_sources VALUES(?,?,?,?,?)',
                          (local_id,book_uid,version,cid,payload))
                changed.add(cid)
            if not excluded:
                for cid in previous:
                    c.execute('DELETE FROM net_sources WHERE local_id=? AND source_uid=? AND cluster_id=?',
                              (local_id,book_uid,cid))
                    changed.add(cid)
            c.execute('UPDATE net_sources SET book_version=? WHERE local_id=? AND source_uid=?',
                      (version,local_id,book_uid))
            self.refresh(c,package_uids,changed,cache=cache)
            result = dict(imported=len(valid)-len(skipped), changed=len(changed), protected=protected)
            if deferred:
                result['deferred_headwords'] = sorted(deferred)
            return result

    def _remove(self,c,column,value):
        rows = list(c.execute(f'SELECT cluster_id,source_uid FROM net_sources WHERE {column}=?',(value,)))
        sources = {r[0] for r in c.execute(f'SELECT source_uid FROM net_books WHERE {column}=?',(value,))}
        c.execute(f'DELETE FROM net_books WHERE {column}=?',(value,))
        c.execute(f'DELETE FROM net_sources WHERE {column}=?',(value,))
        for source in sources:
            if not c.execute('SELECT 1 FROM net_books WHERE source_uid=?',(source,)).fetchone():
                c.execute('DELETE FROM relation_locks WHERE source_book_uid=?',(source,))
                c.execute('DELETE FROM legacy_decisions WHERE source_book_uid=?',(source,))
        affected = {r[0] for r in rows}
        self.refresh(c,clusters=affected)
        return sum(not c.execute('SELECT 1 FROM net_groups WHERE cluster_id=?',(cid,)).fetchone() for cid in affected)

    def uninstall_book(self, book_uid):
        with self.writing() as c, self.preserving_clean(c):
            return self._remove(c,'source_uid',book_uid)

    def unlink_book(self, local_book_id, *, conn=None):
        with self.writing(conn) as c, (self.preserving_clean(c) if conn is None else nullcontext()):
            return self._remove(c,'local_id',local_book_id)

    def link_book(self, local_book_id, source_book_uid):
        with self.writing() as c:
            for table in ('net_books','net_sources'):
                c.execute(f"UPDATE {table} SET local_id=? WHERE local_id='' AND source_uid=?",(local_book_id,source_book_uid))

    def source_metadata(self,local_book_id):
        # The card metadata can predate a network-only update. A composite
        # local book has its own identity, never that of one arbitrary source.
        with self._connect() as c:
            sources = c.execute('SELECT source_uid,book_version FROM net_books WHERE local_id=? LIMIT 2',
                                (local_book_id,)).fetchall()
            return dict(book_uid=sources[0][0],version=sources[0][1]) if len(sources)==1 else {}

    def source_for_book(self,local_book_id):
        return self.source_metadata(local_book_id).get('book_uid')

    def export_book(self, book_uid, *, local=False):
        with self._connect() as c:
            column = 'local_id' if local else 'source_uid'
            parts = {}
            for cid,payload in c.execute(f'SELECT cluster_id,payload FROM net_sources WHERE {column}=? ORDER BY cluster_id',(book_uid,)):
                parts.setdefault(cid,[]).append(json.loads(payload))
            # Export author contributions only. Personal overrides/exception
            # locks are private and travel exclusively in a profile backup.
            return [_combine(items) for items in parts.values()]

    def revise(self, cluster_id, patch):
        with self.writing() as c, self.preserving_clean(c):
            row = c.execute('SELECT payload FROM net_groups WHERE cluster_id=?',(cluster_id,)).fetchone()
            if not row:
                raise ValueError('关系组不存在')
            old = json.loads(row[0])
            if not patch or set(patch) - {'members','relations','condition','condition_rules','version','title',
                                          'context_required','allow_bare'}:
                raise ValueError('不能修改关系组身份')
            new = validate_network({'clusters':[{**old,**patch}]},partial=True)['clusters'][0]
            new = self._resolve(c,new,strict=True)
            if self.db and len(new['members'])<2:
                raise ValueError('修订关系组至少保留两个成员')
            if self.db and len(self._resolve(c,new)['members']) != len(new['members']):
                raise ValueError('修订成员必须是已装词条或显式书外词')
            new['version'] = max(old['version']+1,new['version'])
            row = c.execute('SELECT payload FROM net_edits WHERE cluster_id=?',(cluster_id,)).fetchone()
            edit = json.loads(row[0]) if row else {'fields':{},'members':{}}
            edit['fields'].update({k:new[k] for k in patch if k not in ('members','version')})
            current, wanted = _members(old), _members(new)
            for key in current.keys() - wanted.keys():
                edit['members'][key] = None
            for key,m in wanted.items():
                delta = {k:v for k,v in m.items() if current.get(key,{}).get(k)!=v}
                if delta:
                    edit['members'][key] = {**(edit['members'].get(key) or {}),**delta}
            # A temporarily uninstalled edited member is absent from the live
            # view. Keep its former value for a later reinstallation.
            if 'snapshot' in edit:
                for key,member in _members(edit['snapshot']).items():
                    if key not in wanted and key not in current and edit['members'].get(key):
                        new['members'].append(member)
            edit['snapshot'] = new
            c.execute('INSERT OR REPLACE INTO net_edits VALUES(?,?)',(cluster_id,_json(edit)))
            self._materialize(c,cluster_id)
            return json.loads(c.execute('SELECT payload FROM net_groups WHERE cluster_id=?',(cluster_id,)).fetchone()[0])

    def has_source(self, book_uid):
        with self._connect() as c:
            return c.execute('''SELECT 1 FROM net_books b JOIN net_sources s USING(local_id,source_uid)
                                WHERE b.source_uid=? LIMIT 1''',(book_uid,)).fetchone() is not None

    def groups_for(self, member_ref, lang=None):
        uid, usage = member_ref.get('sense_uid'), member_ref.get('usage_id')
        with self._connect() as c:
            if uid:
                rows = c.execute('''SELECT DISTINCT payload FROM net_groups JOIN net_refs USING(cluster_id)
                    WHERE sense_uid=? AND (?='' OR usage_id=?) ORDER BY cluster_id''',(uid,usage or '',usage))
            else:
                rows = c.execute('SELECT payload FROM net_groups ORDER BY cluster_id')
            groups = []
            for row in rows:
                group = json.loads(row[0])
                if lang and group['lang']!=lang:
                    continue
                if uid:
                    found = any(not m.get('candidate_only') and m['member_ref'].get('sense_uid')==uid and (not usage or m['member_ref']['usage_id']==usage)
                                for m in group['members'])
                else:
                    found = any(m['member_ref']=={'lang':group['lang'],**member_ref} for m in group['members'])
                if found:
                    groups.append(group)
            return groups

    def visible_groups(self, member_ref, lang, installed_senses, max_level='', *, groups=None):
        levels = {'A1':1,'A2':2,'B1':3,'B2':4,'C1':5,'C2':6}
        ceiling = levels.get(max_level.upper(),7)
        result = []
        for group in (groups if groups is not None else self.groups_for(member_ref,lang)):
            # A single approved answer has no general comparison to display on a card.
            if lang == 'en' and len(group['members']) == 2 and len(group['relations']) == 1:
                rules = group['relations'][0].get('condition_rules', {})
                if (len(rules.get('only_slots', ())) == 1 and
                        all(m.get('anchor') in rules.get('skip_bare_for', ()) for m in group['members'])):
                    continue
            members = [m for m in group['members'] if 'sense_uid' in m['member_ref'] and not m.get('candidate_only')
                       and m['member_ref']['sense_uid'] in installed_senses
                       and levels.get(m.get('cefr_level','').upper(),7)<=ceiling]
            if len(members)<2:
                continue
            def current(m):
                ref = m['member_ref']
                return ref['sense_uid']==member_ref['sense_uid'] and (
                    not member_ref.get('usage_id') or ref['usage_id']==member_ref['usage_id'])
            if not any(map(current,members)):
                continue
            kinds = {edge['type'] for edge in group['relations']}
            if group.get('explicit_only'):
                # A polysemous intermediary does not make its neighbours
                # interchangeable. Use the same directed pairs as grading.
                from app.core.relations import _pairs
                targets = [m for m in members if current(m)]
                linked = [pair for target in targets for other in members if other is not target
                          for pair in _pairs(group, target, other, '')]
                if not linked:
                    continue
                members = [m for m in members if any(m is p.target or m is p.candidate for p in linked)]
                kinds = {p.kind for p in linked}
            # A title or a profile can itself name a filtered member. Do not
            # expose hidden endpoints, raw condition rules or their metadata.
            shown = {m.get('headword','').lower() for m in members}
            hidden = {(m.get('headword') or m['member_ref'].get('headword','')).lower()
                      for m in group['members'] if m not in members} - shown - {''}
            def clean(text):
                return comparison_text(text,hidden)
            display = []
            for m in members:
                fields = ('headword','pos','cefr_level','entry_source','entry_id')
                row = {k:m[k] for k in fields if k in m}
                row.update(member_ref={k:m['member_ref'][k] for k in ('sense_uid','usage_id')},current=current(m),
                           profile=clean(m.get('profile')),cue_tag=clean(m.get('cue_tag')),gloss_zh=clean(m.get('gloss_zh')))
                display.append(row)
            kind = 'family' if group['kind']=='Family' else ('near' if not kinds else next(iter(kinds)) if len(kinds)==1 else 'mixed')
            result.append(dict(kind=group['kind'],relation=kind,title=clean(group.get('title')),
                               condition=clean(group.get('condition')),members=display))
        return result

    def checks_for(self, context_id):
        with self._connect() as c:
            return [dict(r) for r in c.execute('SELECT * FROM net_checks WHERE context_id=? ORDER BY cluster_id,candidate_key',(context_id,))]

    def decisions_for(self, fingerprint, matches):
        """Use the slot index first; compare old spellings with the same rules as new answers."""
        if not fingerprint:
            return {}, 'unknown'
        with self._connect() as c:
            locks = {r['state']:r['note'] for r in c.execute('''SELECT candidate,state,note FROM relation_locks
                WHERE context_fingerprint=? AND stale=0 ORDER BY rowid''',(fingerprint,)) if matches(r['candidate'])}
            states = {r['state'] for r in c.execute('''SELECT candidate,state FROM legacy_decisions
                WHERE context_fingerprint=?''',(fingerprint,)) if matches(r['candidate'])}
        return locks, next((s for s in ('confirmed_deny','confirmed_allow') if s in states), 'unknown')

    def installed_ipa(self, lang, word):
        """Only use unambiguous pronunciations from installed senses; never open an online dictionary."""
        from app.core.importer import _normalized
        from app.core.relation_sync import local_entry
        with self.db._connect_user() as conn:
            self.attach(conn)
            rows = conn.execute('''SELECT sense_uid FROM lemmas JOIN sense_index USING(lemma_uid)
                                   WHERE lang=? AND normalized=?''',(lang,_normalized(word)))
            sounds = {e.ipa for uid, in rows if (e := local_entry(self.db,conn,uid))}
        return sounds.pop() if len(sounds)==1 else ''

    def put_lock(self, fingerprint, candidate, state, note='', source_book_uid='', *, conn=None):
        candidate = answer_key(candidate)
        if not fingerprint or state not in LOCK_STATES or not candidate:
            raise ValueError('例外锁需要候选词及 allow/deny/pin_note')
        with self.writing(conn) as c:
            if state!='pin_note':
                c.execute("DELETE FROM relation_locks WHERE context_fingerprint=? AND candidate=? AND state!='pin_note'",
                          (fingerprint,candidate))
            c.execute('''INSERT OR REPLACE INTO relation_locks(lock_id,context_fingerprint,candidate,state,note,source_book_uid)
                         VALUES(?,?,?,?,?,?)''',(str(uuid.uuid4()),fingerprint,candidate,state,note,source_book_uid))

    def mark_context_changed(self, old_fingerprint, *, conn=None):
        with self.writing(conn) as c:
            return c.execute('UPDATE relation_locks SET stale=1 WHERE context_fingerprint=?',(old_fingerprint,)).rowcount

    def pending_locks(self):
        with self._connect() as c:
            return [dict(r) for r in c.execute('SELECT * FROM relation_locks WHERE stale=1 ORDER BY rowid')]

    def set_legacy_state(self, fingerprint, candidate, state, source_book_uid=''):
        candidate = answer_key(candidate)
        if not fingerprint or not candidate or state not in HISTORY_STATES:
            raise ValueError('历史状态必须是 confirmed_allow/confirmed_deny/unknown')
        with self.writing() as c:
            c.execute('INSERT OR REPLACE INTO legacy_decisions VALUES(?,?,?,?)',(fingerprint,candidate,state,source_book_uid))

    def mark_entry_edited(self, entry_key, payload, *, conn=None):
        with self.writing(conn) as c:
            c.execute('INSERT OR REPLACE INTO entry_baselines VALUES(?,?,1)',(entry_key,_digest(_json(payload))))

    def entry_is_protected(self, entry_key):
        with self._connect() as c:
            row = c.execute('SELECT user_edited FROM entry_baselines WHERE entry_key=?',(entry_key,)).fetchone()
            return bool(row and row[0])
