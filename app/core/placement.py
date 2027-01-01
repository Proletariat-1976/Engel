"""Durable diagnostic and screening sessions, bound to one desktop profile."""
from __future__ import annotations

import hashlib
import json
import uuid
from collections import defaultdict
from typing import Literal

from pydantic import BaseModel, Field

from app.core import placement_pool as pool, placement_schedule as schedule, placement_scoring as scoring
from app.core.books import LEVELS
from app.core.database import utc_now_iso
from app.core.training import encode
from app.plugins.base import compute_blank_word_counts
from app.plugins.registry import registry


class PlacementRequest(BaseModel):
    lang: str
    action: Literal['start', 'resume', 'answer', 'listened', 'confirm', 'dispute', 'pause', 'finish', 'apply', 'collect', 'undo', 'delete']
    run_id: str = ''
    question_id: str = ''
    mode: Literal['placement', 'screening', 'verify', 'recheck'] = 'placement'
    cue: Literal['bridge', 'target', 'zh'] = 'bridge'
    limit: int | None = Field(None, ge=1, le=120)
    level: str = ''
    book_id: str = ''
    book_ids: list[str] = Field(default_factory=list, max_length=500)
    apply_cards: bool = False
    answers: list[str] = Field(default_factory=list, max_length=32)
    give_up: bool = False
    used_audio: bool = False


def fingerprint(entry, ctx):
    # Exclude unrelated examples but include the selected reading and accepted answers.
    data = [entry.model_dump(exclude={'contexts'}), entry.cue_tag, ctx.model_dump()]
    return hashlib.sha256(encode(data).encode()).hexdigest()


def _start(db, req):
    limit = req.limit or (36 if req.mode == 'placement' else 30)
    if req.mode == 'placement' and limit < 30:
        raise ValueError('定级预算至少 30 题，可随时提前结束')
    selected_books = list(dict.fromkeys(b.strip() for b in req.book_ids if b and b.strip()))
    if selected_books:
        if req.mode != 'placement':
            raise ValueError('仅水平测试支持多选词书范围')
        valid_ids = {b['id'] for b in pool.inventory(db, req.lang)['books']}
        if not set(selected_books) <= valid_ids:
            raise ValueError('所选词书不可用或已卸载，请重新选择')
        rows = pool.pool(db, req.lang, req.mode, req.level, req.book_id, book_ids=selected_books)
    else:
        rows = pool.pool(db, req.lang, req.mode, req.level, req.book_id)
    if not rows:
        raise ValueError('所选范围暂无符合条件的普通训练题，请检查范围或到期时间')
    present = {r['level'] for r in rows}
    levels = [v for v in LEVELS if v in present]
    current = req.level if req.level in levels else levels[len(levels) // 2]
    groups = defaultdict(list)
    for row in rows:
        key = row['level'] if req.mode == 'placement' else 'all'
        # Keep a reserve for substitutions, without rewriting an entire course per answer.
        if len(groups[key]) < limit * 2:
            groups[key].append(row)
    stats = {v: dict(n=0, points=0, forms=0, independent=0, exact=0, assisted=0, form_slip=0,
                     synonym=0, typo=0, miss=0, give_up=0) for v in levels}
    return dict(id=uuid.uuid4().hex, mode=req.mode, lang=req.lang, created_at=utc_now_iso(), algorithm=1,
                level=req.level, book_id=req.book_id, book_ids=selected_books if req.mode == 'placement' else [],
                cue=req.cue, levels=levels, stats=stats,
                current=current, origin=current, direction=0, group=[], confirming=False,
                queue=dict(groups), status='active', count=0, limit=limit, question=None, skipped=0,
                disputed=0, weak=[], applied=False, collected=False, changes=0)


def _load(conn, lang, run_id):
    row = conn.execute('SELECT payload FROM placement_runs WHERE id=? AND lang=?', (run_id, lang)).fetchone()
    if not row:
        raise ValueError('此档案或语种中没有该场测试')
    run = json.loads(row[0])
    if run['id'] != run_id or run['lang'] != lang:
        raise ValueError('测试记录不匹配')
    return run


def _save(conn, run):
    conn.execute('''INSERT INTO placement_runs VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                    status=excluded.status,payload=excluded.payload''',
                 (run['id'], run['lang'], run['mode'], run['status'], run['created_at'], encode(run)))


def _finish(run):
    run.update(status='done', question=None, queue={})


def _task(db, conn, run, item):
    cid = item['card_id']
    card = db.get_card(cid)
    if not card or card.lang != run['lang'] or card.updated_at != item['updated_at']:
        return None
    reserved = schedule.pending(conn, cid)
    if bool(reserved) != (run['mode'] == 'verify'):
        return None
    previous = json.loads(reserved['payload']) if reserved else {}
    pair = pool.pick(db, card, item['book_id'], previous)
    if not pair:
        return None
    entry, ctx = pair
    public = scoring.prompt(db, entry, ctx, run['cue'])
    if not public:
        return None
    turn = conn.execute('SELECT payload FROM study_turns WHERE card_id=?', (cid,)).fetchone()
    return dict(**item, **public, id=uuid.uuid4().hex, sense_uid=entry.sense_uid, usage_id=ctx.usage_id,
                context_id=ctx.id, fingerprint=fingerprint(entry, ctx), turn=turn[0] if turn else None,
                pending=reserved, transfer=bool(previous and previous.get('sentence') != ctx.sentence),
                shown_at=utc_now_iso(), attempt=0, tried=[], typo=False, assisted=False)


def _next(db, conn, run, substitute=''):
    if run['count'] >= run['limit']:
        return _finish(run)
    groups = run['queue']
    while any(groups.values()):
        if run['mode'] == 'placement':
            key = substitute or run['current']
            if not groups[key]:
                if substitute:
                    return _finish(run)
                levels = run['levels']
                origin = levels.index(key)
                key = min((k for k in levels if groups[k]), key=lambda k: abs(levels.index(k) - origin))
                run.update(current=key, group=[], confirming=True)
            item = groups[key].pop(0)
        else:
            if substitute:
                idx = next((i for i, v in enumerate(groups['all']) if v['level'] == substitute), None)
                if idx is None:
                    return _finish(run)
            else:
                idx = 0
            item = groups['all'].pop(idx)
        q = _task(db, conn, run, item)
        if q:
            run['question'] = q
            return
        run['skipped'] += 1
    _finish(run)


def _material(db, run, q):
    card = db.get_card(q['card_id'])
    if not card or card.lang != run['lang'] or card.updated_at != q['updated_at']:
        return None
    pair = pool.pick(db, card, q['book_id'], context_id=q['context_id'])
    return pair if pair and fingerprint(*pair) == q['fingerprint'] else None


def _view(db, run):
    result = {k:run[k] for k in ('id','mode','lang','status','count','limit','skipped','disputed',
                                  'changes','applied','collected','created_at')}
    rows = scoring.report(run)
    options = []
    if run['mode'] == 'placement' and run['status'] == 'done' and not run['applied']:
        levels = [r['level'] for r in rows if r['band'] == '高熟练级']
        if levels:
            options = pool.disable_options(db, run['lang'], levels, book_ids=run.get('book_ids') or None)
    q = run['question']
    question = {k:q[k] for k in ('id','sentence','gloss','cue','cue_lang','pos','lang','level',
                                  'blanks','feedback','message')} if q else None
    if q:
        if q.get('tense_hint'):
            question['tense_hint'] = q['tense_hint']
        # A paused run from the initial release has no per-slot word counts.
        counts = q.get('counts')
        if not counts and (pair := _material(db, run, q)):
            ctx = pair[1]
            counts = compute_blank_word_counts(ctx.blank_answers or [ctx.target_form])
        question.update(counts=counts or [1]*q['blanks'], used_audio=q.get('used_audio', False))
    return dict(result, report=rows, weak_count=len(run['weak']), disable_books=options, question=question,
                book_ids=run.get('book_ids') or [],
                can_undo=bool(run['changes'] and not run.get('undone')))


class Placement:
    def __init__(self, session):
        self.session = session
        self.db = session.db

    def audio_target(self, lang, run_id, question_id):
        # Resolve only the active prompt. Never send the blind answer to the client.
        with self.db._connect_user() as conn:
            run = _load(conn, lang, run_id)
            q = run['question']
            if not q or q['id'] != question_id or run['status'] != 'active' or q['feedback']:
                raise ValueError('题目已变化，请重新进入当前题')
            pair = _material(self.db, run, q)
            if not pair:
                raise ValueError('题目已失效')
            return pair[0].headword

    def overview(self, lang, counts_only=False):
        if not registry.has(lang):
            raise ValueError('未安装该语种')
        with self.db._connect_user() as conn:
            if counts_only:
                count = conn.execute('''SELECT count(*) FROM placement_pending p JOIN cards c USING(card_id)
                    WHERE c.lang=? AND c.lifecycle_state='new' AND p.due_at<=?''', (lang, utc_now_iso())).fetchone()[0]
                return dict(verify_count=len(pool.pool(self.db, lang, 'verify')) if count else 0)
            data = pool.inventory(self.db, lang)
            data['history'] = [dict(r) for r in conn.execute('''SELECT id,mode,created_at,status,
                json_extract(payload,'$.count') AS count,
                coalesce(json_extract(payload,'$.changes'),0) AS changes,
                coalesce(json_extract(payload,'$.undone'),0) AS undone
                FROM placement_runs WHERE lang=?
                ORDER BY status='done',created_at DESC LIMIT 100''', (lang,))]
            active = next((r for r in data['history'] if r['status'] == 'active'), None)
            data['active'] = _view(self.db, _load(conn, lang, active['id'])) if active else None
            return data

    def command(self, req):
        if not registry.has(req.lang):
            raise ValueError('未安装该语种')
        with self.session._command() as conn:
            run = _start(self.db, req) if req.action == 'start' else _load(conn, req.lang, req.run_id)
            if req.action == 'delete':
                conn.execute('DELETE FROM placement_items WHERE run_id=?', (run['id'],))
                conn.execute('DELETE FROM placement_changes WHERE run_id=?', (run['id'],))
                conn.execute('DELETE FROM placement_runs WHERE id=? AND lang=?', (run['id'], req.lang))
                return dict(deleted=True, id=run['id'])
            if req.action in ('start','resume') and run['status'] != 'done':
                conn.execute('''UPDATE placement_runs SET status='paused',payload=json_set(payload,'$.status','paused')
                    WHERE lang=? AND status='active' AND id!=?''', (req.lang,run['id']))
                run['status'] = 'active'
                if req.action == 'start':
                    _next(self.db, conn, run)
                    if not run['question']:
                        raise ValueError('当前范围没有可用的普通语境题')
            elif run['status'] == 'done':
                self._closed(conn, run, req)
            elif run['status'] != 'active':
                raise ValueError('请先恢复此场测试')
            elif req.action == 'pause':
                run['status'] = 'paused'
            elif req.action == 'finish':
                _finish(run)
            else:
                self._answer(conn, run, req)
            _save(conn, run)
            return _view(self.db, run)

    def _answer(self, conn, run, req):
        q = run['question']
        if req.question_id != q['id']:
            if conn.execute('SELECT 1 FROM placement_items WHERE run_id=? AND question_id=?',
                            (run['id'],req.question_id)).fetchone():
                return
            raise ValueError('题目已变化，请恢复本场测试')
        if req.action not in ('answer','listened','confirm','dispute'):
            raise ValueError('请先完成测试')
        if req.action in ('answer','listened') and q['feedback']:
            return
        if req.action == 'listened' or (req.action == 'answer' and req.used_audio):
            q.update(used_audio=True, assisted=True)
            if req.action == 'listened':
                return
        pair = _material(self.db, run, q)
        if not pair:
            run['skipped'] += 1
            return _next(self.db, conn, run)
        if req.action == 'answer':
            if any(len(a) > 500 for a in req.answers):
                raise ValueError('输入过长')
            return scoring.evaluate(self.db, q, *pair, req.answers, req.give_up)
        if not q['feedback']:
            raise ValueError('请先作答')
        q['dispute'] = req.action == 'dispute'
        if q['dispute']:
            run['disputed'] += 1
        else:
            scoring.update(run, q)
            if q['feedback']['verdict'] in ('give_up','miss','form_slip'):
                run['weak'].append(q['card_id'])
            if run['mode'] != 'placement':
                schedule.calibrate(self.session, conn, run, q)
        conn.execute('INSERT INTO placement_items VALUES(?,?,?,?)', (run['id'],q['id'],q['card_id'],encode(q)))
        _next(self.db, conn, run, q['level'] if q['dispute'] else '')

    def _closed(self, conn, run, req):
        if req.action == 'apply':
            if run['mode'] != 'placement':
                raise ValueError('仅定级报告需要手动应用')
            if run['applied']:
                return
            allowed = {b['id'] for b in _view(self.db, run)['disable_books']}
            if not set(req.book_ids) <= allowed:
                raise ValueError('词书范围已变化，请重新查看报告')
            if not req.apply_cards and not req.book_ids:
                raise ValueError('请选择要应用的项目')
            schedule.backup(self.db, run)
            if req.apply_cards:
                for row in conn.execute('SELECT payload FROM placement_items WHERE run_id=?', (run['id'],)):
                    q = json.loads(row[0])
                    if q['dispute']:
                        continue
                    if not _material(self.db, run, q):
                        run['skipped'] += 1
                        continue
                    schedule.calibrate(self.session, conn, run, q)
            conn.executemany('UPDATE books SET enabled=0 WHERE id=? AND lang=?',
                             [(bid,req.lang) for bid in req.book_ids])
            run.update(applied=True, disabled=req.book_ids, apply_cards=req.apply_cards)
        elif req.action == 'collect' and not run['collected'] and run['weak']:
            schedule.backup(self.db, run)
            pool.collect(self.db, req.lang, run['weak'])
            run['collected'] = True
        elif req.action == 'undo':
            schedule.undo(self.session, conn, run)
        elif req.action not in ('resume','finish','confirm','answer','dispute','collect','pause'):
            raise ValueError('此场测试已结束')
