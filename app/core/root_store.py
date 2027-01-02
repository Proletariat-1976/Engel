"""Editorial roots, separate from grading. Resolve membership and progress at read time."""
from __future__ import annotations

import gzip
import json
import sqlite3
import unicodedata
from collections import defaultdict
from contextlib import closing, contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from app.core.scheduler import MASTERY_DAYS, parse_utc

BUILTIN = 'engel:roots:phase1-samples'  # Stable across editions, including the full index.
BUILTIN_VERSION = '7'
TABLES = ('root_packages', 'roots', 'entry_roots', 'root_false_friends', 'cognates')
Key = Annotated[str, StringConstraints(min_length=1, max_length=256, pattern=r'^\S(?:[^\r\n\x00]*\S)?$')]


class Record(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class Node(Record):
    root_id: Key
    branch: Literal['latin', 'greek']
    display_lemma: Key
    core_meaning: str = ''
    allomorphs: list[Key] = []
    parent_root_id: Key | None = None
    status: Literal['active', 'registry'] = 'active'
    suppletion_group: Key | None = None
    evidence: dict = {}


class Edge(Record):
    sense_uid: Key
    root_id: Key
    branch_group: str = ''
    breakdown: str = ''
    bridge: str = ''
    display_tier: Literal['primary', 'distant', 'evidence_only'] = 'primary'
    relation_note: str = ''
    usage_ids: list[Key] = []


class Contrast(Record):
    root_id: Key
    target_sense_uid: Key | None = None
    target_root_id: Key | None = None
    note_zh: Key


class Cognate(Record):
    sense_uid_a: Key
    lang_a: Key
    word_a: Key
    sense_uid_b: Key
    lang_b: Key
    word_b: Key
    note_zh: str = ''


class Package(Record):
    package_uid: Key
    version: Key = '1'
    lang: Key = 'en'
    source: str = ''
    roots: list[Node]
    entry_roots: list[Edge]
    false_friends: list[Contrast] = []
    cognates: list[Cognate] = []


def validate_package(raw, lang=None):
    try:
        p = Package.model_validate(raw)
    except ValidationError as exc:
        raise ValueError('词根包字段格式错误') from exc
    if lang is not None and p.lang != lang:
        raise ValueError('词根包与词书语种不符')
    parents = {n.root_id: n.parent_root_id for n in p.roots}
    if len(parents) != len(p.roots):
        raise ValueError('词根包包含重复 root_id')
    for node in p.roots:
        if node.display_lemma.startswith('-') or node.display_lemma.endswith('-'):
            raise ValueError('前后缀不能独立建族')
        key, seen = node.root_id, set()
        while key:
            if key in seen or key not in parents:
                raise ValueError('词根上级不存在或形成循环')
            seen.add(key)
            key = parents[key]
    pairs = set()
    for e in p.entry_roots:
        if e.root_id not in parents or (e.sense_uid, e.root_id) in pairs:
            raise ValueError('词根边重复或未引用包内 root_id')
        pairs.add((e.sense_uid, e.root_id))
    for f in p.false_friends:
        if (f.root_id not in parents or not (f.target_sense_uid or f.target_root_id)
                or f.target_root_id == f.root_id or (f.target_root_id and f.target_root_id not in parents)):
            raise ValueError('假亲戚关系缺少有效目标')
    for pair in p.cognates:
        if pair.lang_a == pair.lang_b or p.lang not in (pair.lang_a, pair.lang_b):
            raise ValueError('同源关系语种不符')
    return p.model_dump(exclude_unset=True)


def _fold(text):
    return ''.join(c for c in unicodedata.normalize('NFD', text.casefold()) if not unicodedata.combining(c))


class RootStore:
    def __init__(self, path: Path, db=None):
        self.path, self.db = Path(path), db
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Each edition owns its definitions. A second book may share a root and
        # contribute new senses without replacing the first book's edges.
        with self._connect() as c:
            c.executescript('''
                CREATE TABLE IF NOT EXISTS root_packages(
                    package_uid TEXT PRIMARY KEY, version TEXT NOT NULL, lang TEXT NOT NULL, source TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS roots(
                    package_uid TEXT REFERENCES root_packages ON DELETE CASCADE, root_id TEXT NOT NULL,
                    branch TEXT NOT NULL, display_lemma TEXT NOT NULL, core_meaning TEXT NOT NULL,
                    allomorphs_json TEXT NOT NULL, parent_root_id TEXT, status TEXT NOT NULL,
                    suppletion_group TEXT, evidence_json TEXT NOT NULL, PRIMARY KEY(package_uid,root_id));
                CREATE INDEX IF NOT EXISTS by_root ON roots(root_id);
                CREATE TABLE IF NOT EXISTS entry_roots(
                    package_uid TEXT NOT NULL, root_id TEXT NOT NULL, sense_uid TEXT NOT NULL,
                    branch_group TEXT NOT NULL, breakdown TEXT NOT NULL, bridge TEXT NOT NULL,
                    display_tier TEXT NOT NULL, relation_note TEXT NOT NULL, usage_ids TEXT NOT NULL,
                    PRIMARY KEY(package_uid,root_id,sense_uid),
                    FOREIGN KEY(package_uid,root_id) REFERENCES roots ON DELETE CASCADE);
                CREATE INDEX IF NOT EXISTS by_sense ON entry_roots(sense_uid);
                CREATE INDEX IF NOT EXISTS by_family ON entry_roots(root_id);
                CREATE TABLE IF NOT EXISTS root_false_friends(
                    package_uid TEXT NOT NULL, root_id TEXT NOT NULL, target_sense_uid TEXT, target_root_id TEXT,
                    note_zh TEXT NOT NULL, FOREIGN KEY(package_uid,root_id) REFERENCES roots ON DELETE CASCADE);
                CREATE INDEX IF NOT EXISTS reverse_friend ON root_false_friends(target_sense_uid);
                CREATE TABLE IF NOT EXISTS cognates(
                    package_uid TEXT REFERENCES root_packages ON DELETE CASCADE, sense_uid_a TEXT NOT NULL,
                    lang_a TEXT NOT NULL, word_a TEXT NOT NULL, sense_uid_b TEXT NOT NULL,
                    lang_b TEXT NOT NULL, word_b TEXT NOT NULL, note_zh TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS cognates_a ON cognates(sense_uid_a);
                CREATE INDEX IF NOT EXISTS cognates_b ON cognates(sense_uid_b);
            ''')

    @contextmanager
    def _connect(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as c, c:
            c.row_factory = sqlite3.Row
            c.execute('PRAGMA foreign_keys=ON')
            c.execute('PRAGMA temp_store=MEMORY')
            yield c

    def ensure_builtin(self, path: Path):
        if self.package_version(BUILTIN) == BUILTIN_VERSION:
            return
        try:
            with gzip.open(path, 'rb') as stream:
                raw = json.load(stream)
            if not isinstance(raw, dict) or (raw.get('package_uid'), raw.get('version'), raw.get('lang')) != (
                    BUILTIN, BUILTIN_VERSION, 'en'):
                raise ValueError('标识或版本不匹配')
            self.import_package(raw)
        except (OSError, EOFError, ValueError) as exc:
            raise ValueError(f'内置词根索引无效：{exc}') from exc

    def package_version(self, uid):
        with self._connect() as c:
            row = c.execute('SELECT version FROM root_packages WHERE package_uid=?', (uid,)).fetchone()
            return row[0] if row else None

    def remove_package(self, uid):
        with self._connect() as c:
            c.execute('DELETE FROM root_packages WHERE package_uid=?', (uid,))

    def import_package(self, raw, *, conn=None, accepted=None):
        p = Package.model_validate(validate_package(raw))
        if conn is None:
            with self._connect() as c:
                self._write(c, p)
            return
        # SQLite commits the attached store in the same transaction as the
        # membership change. Do not install rejected or deselected identities.
        if p.package_uid == BUILTIN:
            raise ValueError('词书不能覆盖内置词根包')
        if accepted is not None:
            p.entry_roots = [e for e in p.entry_roots if e.sense_uid in accepted]
            p.false_friends = [f for f in p.false_friends if not f.target_sense_uid or f.target_sense_uid in accepted]
            p.cognates = [v for v in p.cognates if (v.sense_uid_a if v.lang_a == p.lang else v.sense_uid_b) in accepted]
        if not any(row[1] == 'etym' for row in conn.execute('PRAGMA database_list')):
            conn.execute('ATTACH DATABASE ? AS etym', (self.path.resolve().as_uri(),))
        self._write(conn, p)

    @staticmethod
    def _write(c, p):
        uid = p.package_uid
        c.execute('DELETE FROM root_packages WHERE package_uid=?', (uid,))
        c.execute('INSERT INTO root_packages VALUES(?,?,?,?)', (uid, p.version, p.lang, p.source))
        c.executemany('INSERT INTO roots VALUES(?,?,?,?,?,?,?,?,?,?)', (
            (uid, n.root_id, n.branch, n.display_lemma, n.core_meaning, json.dumps(n.allomorphs),
             n.parent_root_id, n.status, n.suppletion_group, json.dumps(n.evidence, ensure_ascii=False)) for n in p.roots))
        c.executemany('INSERT INTO entry_roots VALUES(?,?,?,?,?,?,?,?,?)', (
            (uid, e.root_id, e.sense_uid, e.branch_group, e.breakdown, e.bridge, e.display_tier,
             e.relation_note, json.dumps(e.usage_ids)) for e in p.entry_roots))
        c.executemany('INSERT INTO root_false_friends VALUES(?,?,?,?,?)', (
            (uid, f.root_id, f.target_sense_uid, f.target_root_id, f.note_zh) for f in p.false_friends))
        c.executemany('INSERT INTO cognates VALUES(?,?,?,?,?,?,?,?)', (
            (uid, v.sense_uid_a, v.lang_a, v.word_a, v.sense_uid_b, v.lang_b, v.word_b, v.note_zh) for v in p.cognates))

    def _members(self, lang, uids, *, readings=False):
        """Batch lookup by stable identity, including explicit import aliases only."""
        if not self.db:
            return {u: dict(sense_uid=u, headword=u, status='unseen') for u in uids}
        if not uids:
            return {}
        from app.core.catalog import _attach
        result = {}
        with self.db._connect_user() as c:
            _attach(self.db, c)
            rows = c.execute('''SELECT j.value AS requested,s.sense_uid,coalesce(e.headword,l.headword) AS headword,
                    coalesce(e.gloss_zh,l.gloss_zh) AS gloss_zh,coalesce(e.pos,l.pos) AS pos,
                    coalesce(e.cefr_level,l.cefr_level,'') AS cefr_level,
                    c.lifecycle_state,c.reps,c.due_at,json_extract(c.fsrs_state_json,'$.last_review') AS last_review,
                    CASE WHEN ? THEN json_extract(s.payload,'$.extra_fields.usages') END AS usages
                FROM json_each(?) j LEFT JOIN sense_aliases a ON a.alias=j.value
                CROSS JOIN sense_index s ON s.sense_uid=coalesce(a.sense_uid,j.value)
                CROSS JOIN book_entries m USING(entry_source,entry_id)
                CROSS JOIN books b ON b.id=m.book_id AND b.lang=? AND b.uninstalled=0
                LEFT JOIN custom_entries e ON s.entry_source='custom' AND e.id=s.entry_id
                LEFT JOIN lex.entries l ON s.entry_source='seed' AND l.id=s.entry_id
                LEFT JOIN cards c ON c.entry_source=s.entry_source AND c.entry_id=s.entry_id
                    AND c.card_type=CASE b.study_mode WHEN 'recognition' THEN 'recognition' ELSE 'concept_recall' END
                WHERE e.id IS NOT NULL OR l.id IS NOT NULL''',
                (readings, json.dumps(list(uids)), lang))
            for r in rows:
                state = 'unseen'
                if r['lifecycle_state'] in ('active', 'suspended'):
                    due, last = parse_utc(r['due_at']), parse_utc(r['last_review'])
                    if due and last and due - last >= timedelta(days=MASTERY_DAYS):
                        state = 'mastered'
                    elif r['reps'] or last:
                        state = 'learning'
                old = result.get(r['requested'])
                if not old or old['status'] == 'unseen' or state == 'mastered':
                    result[r['requested']] = dict(sense_uid=r['sense_uid'], headword=r['headword'],
                        gloss_zh=r['gloss_zh'], pos=r['pos'], cefr_level=r['cefr_level'], status=state)
                    if r['usages']:
                        result[r['requested']]['usages'] = json.loads(r['usages'])
        return result

    @staticmethod
    def _nodes(c, lang, ids=None, *, evidence=False):
        fields = 'r.*' if evidence else ('r.package_uid, r.root_id, r.branch, r.display_lemma, r.core_meaning, '
                                         'r.allomorphs_json, r.parent_root_id, r.status, r.suppletion_group')
        sql = f'SELECT {fields} FROM roots r JOIN root_packages p USING(package_uid) WHERE p.lang=?'
        args = [lang]
        if ids is not None:
            sql += ' AND root_id IN (SELECT value FROM json_each(?))'
            args.append(json.dumps(list(ids)))
        nodes = {}
        for row in c.execute(sql + ' ORDER BY status, package_uid=? DESC, r.rowid DESC', (*args, BUILTIN)):
            node = dict(row)
            node.pop('package_uid')
            node['allomorphs'] = json.loads(node.pop('allomorphs_json'))
            if evidence:
                node['evidence'] = json.loads(node.pop('evidence_json'))
            nodes.setdefault(node['root_id'], node)
        return nodes

    @staticmethod
    def _edges(c, lang, *, ids=None, senses=None, evidence=False):
        sql = 'SELECT e.* FROM entry_roots e JOIN root_packages p USING(package_uid) WHERE p.lang=?'
        args = [lang]
        if ids is not None:
            sql += ' AND root_id IN (SELECT value FROM json_each(?))'
            args.append(json.dumps(list(ids)))
        if senses is not None:
            sql += ' AND sense_uid IN (SELECT value FROM json_each(?))'
            args.append(json.dumps(list(senses)))
        seen = set()
        for row in c.execute(sql + ' ORDER BY package_uid=? DESC, e.rowid DESC', (*args, BUILTIN)):
            key = row['root_id'], row['sense_uid']
            if key in seen:
                continue
            seen.add(key)
            if not evidence and row['display_tier'] == 'evidence_only':
                continue
            item = dict(row)
            item.pop('package_uid')
            item['usage_ids'] = json.loads(item['usage_ids'])
            yield item

    @staticmethod
    def _friends(c, lang):
        return [dict(r) for r in c.execute('''SELECT DISTINCT root_id,target_sense_uid,target_root_id,note_zh
            FROM root_false_friends JOIN root_packages USING(package_uid) WHERE lang=?''', (lang,))]

    @staticmethod
    def _pairs(c, lang, senses=None):
        # An older book and the builtin may describe the same pair differently.
        # Prefer the builtin as for root edges. Notes are not part of the identity.
        sql = '''SELECT sense_uid_a,lang_a,word_a,sense_uid_b,lang_b,word_b,note_zh
                 FROM cognates v JOIN root_packages USING(package_uid) WHERE '''
        if senses is None:
            sql += '(lang_a=? OR lang_b=?)'
            args = (lang, lang)
        else:
            sql += '''(lang_a=? AND sense_uid_a IN (SELECT value FROM json_each(?)))
                   OR (lang_b=? AND sense_uid_b IN (SELECT value FROM json_each(?)))'''
            args = (lang, json.dumps(list(senses))) * 2
        seen = set()
        for row in c.execute(sql + ' ORDER BY package_uid=? DESC, v.rowid DESC', (*args, BUILTIN)):
            key = tuple(sorted(((row['lang_a'], row['sense_uid_a']), (row['lang_b'], row['sense_uid_b']))))
            if key not in seen:
                seen.add(key)
                yield dict(row)

    def for_entry(self, sense_uid, lang, usage_id=''):
        senses = {sense_uid}
        if self.db:
            with self.db._connect_user() as user:
                senses.update(r[0] for r in user.execute('SELECT alias FROM sense_aliases WHERE sense_uid=?', (sense_uid,)))
        with self._connect() as c:
            edges = [e for e in self._edges(c, lang, senses=senses)
                     if not usage_id or not e['usage_ids'] or usage_id in e['usage_ids']]
            ids = {e['root_id'] for e in edges}
            friends = [f for f in self._friends(c, lang) if f['target_sense_uid'] in senses or f['target_root_id'] in ids]
            nodes = self._nodes(c, lang, ids | {f['root_id'] for f in friends})
            roots = {e['root_id']: {**nodes[e['root_id']], **e} for e in edges}
            for f in friends:
                f.update(nodes[f['root_id']])
            primary = [k for k, n in roots.items() if n['display_tier'] == 'primary' and n['status'] == 'active']
            others = {e['sense_uid'] for e in self._edges(c, lang, ids=primary)
                      if e['display_tier'] == 'primary'} - senses if primary else set()
            pairs = list(self._pairs(c, lang, senses))
        learned = {}
        if others:
            members = self._members(lang, others | senses)
            current = members.get(sense_uid, {}).get('headword')
            for item in sorted(members.values(), key=lambda m: (m['status'] != 'mastered', m['headword'])):
                if item['status'] != 'unseen' and item['headword'] != current and item['sense_uid'] not in senses:
                    learned.setdefault(item['headword'], item)
        targets = defaultdict(dict)
        for row in pairs:
            side = 'b' if row['lang_a'] == lang else 'a'
            uid, target = row['sense_uid_'+side], row['lang_'+side]
            targets[target].setdefault(uid, (row['word_'+side], row['note_zh']))
        cognates = []
        for target, links in targets.items():
            installed = self._members(target, links) if self.db else {}
            for uid, (word, note) in links.items():
                local = installed.get(uid, {})
                cognates.append(dict(lang=target, word=word, note_zh=note, sense_uid=local.get('sense_uid'),
                                      pos=local.get('pos', ''), cefr_level=local.get('cefr_level', '')))
        return dict(roots=list(roots.values()), false_friends=friends,
                    learned_members=list(learned.values())[:5], cognates=cognates)

    def _families(self, c, lang, nodes):
        edges = list(self._edges(c, lang, ids=nodes))
        installed = self._members(lang, {e['sense_uid'] for e in edges}, readings=True)
        groups = defaultdict(dict)
        for e in edges:
            item = installed.get(e['sense_uid'])
            if not item:
                continue
            member = {**e, **item}
            readings = member.pop('usages', [])
            if readings and e['usage_ids']:
                scoped = [u for u in readings if u['id'] in e['usage_ids']]
                if not scoped:
                    continue
                member['gloss_zh'] = '；'.join(dict.fromkeys(u.get('gloss_zh') or u.get('gloss_en','') for u in scoped))
                member['pos'] = ' / '.join(dict.fromkeys(u['pos'] for u in scoped))
            groups[e['root_id']][item['sense_uid']] = member
        for key, node in nodes.items():
            members = sorted(groups[key].values(), key=lambda m: (m['branch_group'], m['headword'], m['sense_uid']))
            size = len({m['headword'].casefold() for m in members})
            learned = len({m['headword'].casefold() for m in members if m['status'] != 'unseen'})
            node.update(size=size, learned=learned, pending_activation=node['status']=='registry' and size>=3)
            yield node, members

    def list_roots(self, lang='en', query='', branch='', status='', limit=100, offset=0, progress='', size='',
                   installed_only=False):
        items, q = [], _fold(query.strip())
        with self._connect() as c:
            nodes = {k: n for k, n in self._nodes(c, lang).items() if not branch or n['branch']==branch}
            for n, members in self._families(c, lang, nodes):
                if installed_only and not members:
                    continue
                if status and (not n['pending_activation'] if status=='pending' else n['status']!=status):
                    continue
                if size and size != ('large' if n['size']>=12 else 'small'):
                    continue
                stage = 'unseen' if not n['learned'] else 'complete' if n['size']==n['learned'] else 'learning'
                if progress and stage != progress:
                    continue
                if q and not any(q in _fold(v) for v in [n['root_id'], n['display_lemma'], n['core_meaning'],
                                    *n['allomorphs'], *(m['headword'] for m in members)]):
                    continue
                items.append(n)
        items.sort(key=lambda n: (n['status'], -n['size'], n['display_lemma']))
        return dict(items=items[offset:offset+limit], total=len(items), offset=offset, limit=limit)

    def family(self, root_id, lang='en'):
        with self._connect() as c:
            nodes = self._nodes(c, lang)
            if root_id not in nodes:
                return None
            root, members = next(self._families(c, lang, {root_id:nodes[root_id]}))
            friends = [f for f in self._friends(c, lang) if f['root_id']==root_id]
            targets = self._members(lang, {f['target_sense_uid'] for f in friends if f['target_sense_uid']})
            for f in friends:
                f['target'] = targets.get(f['target_sense_uid'])
                f['display_lemma'] = nodes.get(f['target_root_id'], {}).get('display_lemma')
            related = [dict(root_id=k, display_lemma=n['display_lemma'], core_meaning=n['core_meaning'],
                            parent=k==root['parent_root_id']) for k,n in nodes.items()
                       if k==root['parent_root_id'] or n['parent_root_id']==root_id]
            return dict(**root, members=members, false_friends=friends, related=related)

    def export_package(self, lang, *, entries=None, book_uid=None):
        """Share only the selected book's editorial links, never profile state or unrelated senses."""
        senses = {e['sense_uid'] for e in entries if e.get('sense_uid')} if entries is not None else None
        with self._connect() as c:
            edges = list(self._edges(c, lang, senses=senses, evidence=True))
            ids = {e['root_id'] for e in edges}
            friends = [f for f in self._friends(c, lang) if senses is None or f['target_sense_uid'] in senses
                       or (not f['target_sense_uid'] and f['root_id'] in ids)]
            pairs = list(self._pairs(c, lang, senses))
            if senses is not None and not (edges or friends or pairs):
                return None
            ids.update(v for f in friends for v in (f['root_id'],f['target_root_id']) if v)
            nodes = self._nodes(c, lang, evidence=senses is None)
            for key in list(ids):
                while (key := nodes[key]['parent_root_id']) and key not in ids:
                    ids.add(key)
            selected = [n for k,n in nodes.items() if senses is None or k in ids]
            if not (selected or pairs):
                return None
            return dict(package_uid=book_uid or 'engel:roots:export', version='1', lang=lang,
                        source='Engel · Kaikki / Wiktionary', roots=selected, entry_roots=edges,
                        false_friends=friends, cognates=pairs)
