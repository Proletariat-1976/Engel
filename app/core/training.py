"""Durable formal turns. Practice deliberately never enters this module."""
from __future__ import annotations

import hashlib
import json
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from functools import wraps
from datetime import datetime, timezone

from app.core.database import utc_now_iso, local_day_start_utc_iso
from app.core.scheduler import format_interval_human, parse_utc
from app.core import holdouts
from app.core.usages import bridge_gloss


@dataclass
class PendingRetest:
    card_id: str
    lang: str
    context_id: str | None
    reason: str
    remaining_gap: int
    aids: tuple[str, ...] = ()


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(',', ':'), sort_keys=True, allow_nan=False)


def atomic(method):
    @wraps(method)
    def action(self, *args, **kwargs):
        with self._command():
            return method(self, *args, **kwargs)
    return action


def record(conn, card, kind, question_id=None, **details):
    conn.execute('INSERT INTO study_events(card_id,lang,occurred,question_id,kind,payload) VALUES (?,?,?,?,?,?)',
                 (card.card_id, card.lang, utc_now_iso(), question_id, kind, encode(details)))


def recent_recall(db, lang, limit=200):
    """One observation per first attempt; neither retries nor manual ratings rewrite it."""
    with db._connect_user() as conn:
        rows = conn.execute('''SELECT payload FROM study_events WHERE lang=? AND kind='attempt'
            AND json_extract(payload,'$.number')=1 AND json_extract(payload,'$.retest')=0
            ORDER BY seq DESC LIMIT ?''',(lang,limit)).fetchall()
    events = [json.loads(r[0]) for r in rows]
    stages = {}
    aids = {}
    for event in events:
        stage = 'form' if event['mode']=='form_drill' else str(event['stage'])
        group = stages.setdefault(stage,dict(total=0,independent=0))
        group['total'] += 1
        group['independent'] += int(event['independent'])
        for aid in event['aids']:
            aids[aid] = aids.get(aid,0)+1
    predicted = [e for e in events if e.get('predicted') is not None and e['mode']!='form_drill']
    fresh = [e for e in events if e.get('holdout')]
    return dict(limit=limit,total=len(events),independent=sum(e['independent'] for e in events),
                holdout=dict(total=len(fresh), independent=sum(e['independent'] for e in fresh)),
                assisted=sum(bool(e['aids']) for e in events),revealed=sum(e['reveal'] for e in events),
                typos=sum(e['verdict']=='typo' for e in events),stages=stages,aids=aids,
                calibration=dict(count=len(predicted),independent=sum(e['independent'] for e in predicted),
                                 mean=sum(e['predicted'] for e in predicted)/len(predicted) if predicted else None))


def load_turn(conn, cid, question_id=None):
    row = conn.execute('SELECT question_id,payload FROM study_turns WHERE card_id=?', (cid,)).fetchone()
    if question_id is not None and (not row or question_id != row[0]):
        raise ValueError('题次已结束或已更新，请重新进入训练')
    return json.loads(row[1]) if row else None


def save_turn(conn, turn):
    conn.execute('''INSERT INTO study_turns VALUES(?,?,?) ON CONFLICT(card_id) DO UPDATE SET
                    question_id=excluded.question_id,payload=excluded.payload''',
                 (turn['card_id'], turn['question_id'], encode(turn)))


def new_turn(cid, context, mode, retest=False):
    return dict(card_id=cid, context_id=context, mode=mode, is_retest=retest,
                question_id=uuid.uuid4().hex, submission_id=uuid.uuid4().hex,
                attempt_number=1, hint_level=0, aids=[], started=utc_now_iso())


def annotate(cue, turn):
    cue.update({k:turn[k] for k in ('question_id','submission_id','attempt_number','aids')})


def turn_source_available(db, row, *, conn):
    if not row['in_scope']:
        return False
    cid = json.loads(row['turn']).get('context_id')
    if not cid or row['card_type'] == 'recognition':
        return True
    if cid.startswith(holdouts.PREFIX):
        card = db._row_to_card(row)
        return holdouts.available(conn, card.entry_source, card.entry_id, cid)
    if cid.startswith('bare:'):
        return True  # Virtual fallback has no owning book.
    return db.study_context_available(conn, row['entry_source'], row['entry_id'], cid)


class Training:
    """SessionManager's persistence boundary. A turn is not a review until committed."""
    _saved_runtime = None

    def _load_runtime(self, conn):
        row = conn.execute('SELECT payload FROM study_runtime WHERE slot=1').fetchone()
        raw = row[0] if row else '{}'
        if raw != self._saved_runtime:
            data = json.loads(raw)
            self._stage0_draining = data.get('draining', {})
            self._stage0_order = data.get('first_test_order', {})
            self._retest_queue = [PendingRetest(**{**item,'aids':tuple(item['aids'])}) for item in data.get('retests', [])]
            self._saved_runtime = raw

    @contextmanager
    def _command(self):
        with self._lock:
            try:
                with self.db.study_transaction() as conn:
                    self._load_runtime(conn)
                    yield conn
                    state = dict(draining=self._stage0_draining, retests=[asdict(r) for r in self._retest_queue])
                    if self._stage0_order:
                        state['first_test_order'] = self._stage0_order
                    data = encode(state)
                    if data != self._saved_runtime:
                        conn.execute('INSERT OR REPLACE INTO study_runtime VALUES(1,?)', (data,))
                self._saved_runtime = data
            except BaseException:
                # This covers a failed COMMIT as well as a failed grading step.
                self._saved_runtime = None
                with self.db._connect_user() as conn:
                    self._load_runtime(conn)
                raise

    def next_item(self, langs=None, force_cooldown_bypass=False, lang=None, study_filter='all'):
        with self._command() as conn:
            result = self._select_item(langs, force_cooldown_bypass, lang, study_filter)
            cue = result.get('cue')
            if not cue or cue['mode']=='stage0_encode':
                return result
            cid = cue['card_id']
            card = self.db.get_card(cid)
            turn = load_turn(conn, cid)
            if cue['mode'] == 'recognition':
                snapshot = encode(cue['recognition'])
                if not turn or turn.get('snapshot') != snapshot:
                    turn = new_turn(cid, None, 'recognition')
                    turn.update(snapshot=snapshot, flipped=False, example_seen=False)
                    save_turn(conn, turn)
                    record(conn, card, 'shown', turn['question_id'], mode='recognition', stage=1)
                annotate(cue, turn)
                cue.update(flipped=turn['flipped'], example_seen=turn['example_seen'])
                return result
            if turn:
                # Re-render from current scope: never replay a removed book's example.
                settings = self.db.get_settings()
                mode = turn['mode']
                if mode=='bare_cue' and (not settings.bare_cue_enabled or not settings.auto_stage2_enabled
                                        or not settings.bare_cue_probability or card.stage<3):
                    mode = 'cloze'
                restored = self._build_cue_for_card(card, settings, turn['hint_level'],
                    forced_context_id=turn['context_id'], forced_mode=mode,
                    is_retest=cue['is_retest'], retest_reason=cue['retest_reason']).model_dump()
                if (turn['context_id'],turn['mode']) != (restored['context_id'],restored['mode']):
                    turn['synonym_streak'] = 0
                    replacement = new_turn(cid, restored['context_id'], restored['mode'], cue['is_retest'])
                    turn.update({k:replacement[k] for k in ('question_id','submission_id','context_id','mode')})
                    record(conn,card,'shown',turn['question_id'],mode=restored['mode'],stage=restored['stage'],
                           context=restored['context_id'],retest=cue['is_retest'],holdout=restored['is_holdout'])
                turn['resumed'] = True
                turn['stage'] = restored['stage']
                save_turn(conn,turn)
                result['cue'] = cue = restored
                if 'zh' in turn['aids'] and cue['gloss_l2'] and cue['bridge_lang'] == 'zh':
                    cue['assisted_zh'] = self._hint_entry(card, cue['context_id']).gloss_zh
                if (cue['gloss_l2'] and cue['bridge_lang'] == 'en'
                        and turn.get('bridge_question_id') == turn['question_id']):
                    cue['assisted_bridge'] = bridge_gloss(self._hint_entry(card, cue['context_id']))
                cue['resumed'] = True
            else:
                turn = new_turn(cid, cue['context_id'], cue['mode'], cue['is_retest'])
                turn['stage'] = cue['stage']
                save_turn(conn,turn)
                record(conn,card,'shown',turn['question_id'],mode=cue['mode'],stage=cue['stage'],
                       context=cue['context_id'],retest=cue['is_retest'],holdout=cue['is_holdout'])
            annotate(cue, turn)
            return result

    def mark_aid(self, card_id, question_id, aid):
        with self._command() as conn:
            turn = load_turn(conn,card_id,question_id)
            if not turn or aid not in ('paste','audio'):
                raise ValueError('无效的辅助记录')
            self._add_aid(conn,turn,aid)
            return {'ok':True}

    def _add_aid(self,conn,turn,aid):
        if aid not in turn['aids']:
            turn['aids'].append(aid)
            if aid in ('text','letters'):
                turn['hint_level'] = max(turn['hint_level'], 2 if aid=='letters' else 1)
            save_turn(conn,turn)
            record(conn,self.db.get_card(turn['card_id']),'aid',turn['question_id'],aid=aid,started=turn['started'])

    def request_hint(self, card_id, context_id, mode, next_hint_level, is_retest=False,
                     retest_reason=None, chinese=False, question_id=None, bridge=False):
        with self._command() as conn:
            turn = load_turn(conn,card_id,question_id)
            if bridge and (not question_id or not turn or turn.get('stage') not in (2, 3)
                           or not self.db.in_scope(card_id)):
                raise ValueError('桥接辅助需要有效题次')
            if turn:
                context_id, mode = turn['context_id'],turn['mode']
                is_retest = turn['is_retest']
                next_hint_level = max(turn['hint_level'],next_hint_level)
            elif (context_id or '').startswith(holdouts.PREFIX):
                raise ValueError('留出题需要有效题次')
            result = self._hint(card_id,context_id,mode,next_hint_level,is_retest,retest_reason,
                                chinese=chinese,bridge=bridge)
            if not turn:
                turn = new_turn(card_id,context_id,mode,is_retest)
                save_turn(conn,turn)
            if 'gloss_en' in result:
                # A replaced question retains the aid for scoring but must not reveal a new reading.
                turn['bridge_question_id'] = question_id
                if 'bridge' in turn['aids']:
                    save_turn(conn, turn)
                else:
                    self._add_aid(conn, turn, 'bridge')
            elif chinese or bridge:
                self._add_aid(conn,turn,'zh')
            else:
                cue = result['cue']
                if cue['hint_texts']:
                    self._add_aid(conn,turn,'text')
                if cue['hint_level']==2:
                    self._add_aid(conn,turn,'letters')
                annotate(cue,turn)
            return result

    def _validate_recognition_turn(self, conn, card_id, question_id):
        turn = load_turn(conn, card_id, question_id)
        card = self.db.get_card(card_id)
        if (not turn or turn['mode'] != 'recognition' or not card or card.card_type != 'recognition'
                or card.lifecycle_state not in ('new','active') or not self.db.in_scope(card_id)
                or turn['snapshot'] != encode(self._recognition_payload(card))):
            raise ValueError('认读题目或训练范围已变化，请重新取题')
        return turn, card

    def recognition_action(self, card_id, question_id, action):
        with self._command() as conn:
            turn, card = self._validate_recognition_turn(conn, card_id, question_id)
            if action == 'flip':
                turn['flipped'] = True
            elif action == 'example' and not turn['flipped'] and json.loads(turn['snapshot'])['examples']:
                turn['example_seen'] = True
            else:
                raise ValueError('当前题次不能执行该操作')
            save_turn(conn, turn)
            return dict(ok=True, flipped=turn['flipped'], example_seen=turn['example_seen'])

    def submit_recognition(self, card_id, question_id, submission_id, rating):
        if type(rating) is not int or rating not in (1,2,3,4) or not question_id or not submission_id:
            raise ValueError('认读提交缺少题次或有效评分')
        fingerprint = hashlib.sha256(encode([question_id,card_id,'recognition',rating]).encode()).hexdigest()
        with self._command() as conn:
            receipt = conn.execute('SELECT fingerprint,result FROM study_receipts WHERE submission_id=?', (submission_id,)).fetchone()
            if receipt:
                if receipt['fingerprint'] != fingerprint:
                    raise ValueError('本次评分已提交，如需修改请用改判')
                return json.loads(receipt['result'])
            turn, card = self._validate_recognition_turn(conn, card_id, question_id)
            if turn['submission_id'] != submission_id or not turn['flipped']:
                raise ValueError('请先翻面并使用当前题次提交评分')
            now = datetime.now(timezone.utc)
            if card.lifecycle_state == 'active' and (due := parse_utc(card.due_at)) and due > now:
                raise ValueError('此卡尚未到期，请重新取题')
            settings = self.db.get_settings()
            if not self.db.get_latest_review_log_for_card(card_id):
                counts = self.db.recognition_counts(card.lang, local_day_start_utc_iso(), now,
                                                   settings.daily_recognition_new_limit)
                if counts['introduced_today'] >= settings.daily_recognition_new_limit:
                    raise ValueError('今日认读新学额度已用完')
            card, before = self._fsrs(settings).review(card, rating, settings, now=now)
            evidence = dict(example_seen=turn['example_seen'], retention=settings.desired_retention)
            log = self.db.insert_review_log(dict(card_id=card_id, reviewed_at=now.isoformat(), card_type='recognition',
                stage=1, verdict='self_rating', rating=rating, prev_fsrs_state=before, evidence=evidence), card=card)
            record(conn, card, 'recognition_rating', question_id, rating=rating, log=log, **evidence)
            result = dict(ok=True, log_id=log, rating=rating, next_due_human=format_interval_human(card.due_at, now),
                          card_snapshot=card.model_dump())
            conn.execute('DELETE FROM study_turns WHERE card_id=?', (card_id,))
            self._save_receipt(conn, submission_id, card_id, fingerprint, result)
            return result

    @staticmethod
    def _save_receipt(conn, submission_id, card_id, fingerprint, result):
        # Keep only the reading identity in user_data.db. Re-project editorial
        # notes from the current profile when an already graded turn is retried.
        if (info := result.get('reveal_info')) and 'root_data' in info:
            info = info.copy()
            info.pop('root_data')
            result = {**result, 'reveal_info':info}
        conn.execute('INSERT INTO study_receipts VALUES(?,?,?,?)', (submission_id,card_id,fingerprint,encode(result)))
        # Older closed ids remain invalid forever; keep only recent response bodies.
        conn.execute('DELETE FROM study_receipts WHERE rowid <= (SELECT rowid FROM study_receipts ORDER BY rowid DESC LIMIT 1 OFFSET 256)')

    def submit_answer(self, card_id, context_id, mode, user_answers, hint_level=0, *,
                      question_id=None, submission_id=None, **options):
        # Scripted local callers may grade a supplied card directly. The HTTP API
        # always requires both ids issued by next_item (including after a typo).
        with self._command() as conn:
            if bool(question_id) != bool(submission_id):
                raise ValueError('缺少题次或提交编号')
            if submission_id:
                key = encode([question_id,card_id,context_id,mode,user_answers,options.get('reveal',False)])
                fingerprint = hashlib.sha256(key.encode()).hexdigest()
                receipt = conn.execute('SELECT fingerprint,result FROM study_receipts WHERE submission_id=?',
                                       (submission_id,)).fetchone()
                if receipt:
                    if receipt[0] != fingerprint:
                        raise ValueError('这次提交已处理，请重新进入训练')
                    saved = json.loads(receipt[1])
                    if (info := saved.get('reveal_info')) and info.get('sense_uid'):
                        info['root_data'] = self.db.roots.for_entry(info['sense_uid'],saved['card_snapshot']['lang'],
                                                                   info.get('usage_id',''))
                    return saved
            turn = load_turn(conn,card_id,question_id)
            card = self.db.get_card(card_id)
            if not card:
                raise ValueError('卡片不存在')
            if card.card_type == 'recognition' or mode == 'recognition':
                raise ValueError('认读卡须通过翻卡自评提交')
            if submission_id:
                if (turn['submission_id']!=submission_id or (turn['context_id'],turn['mode'])!=(context_id,mode)
                        or not self.db.in_scope(card_id)):
                    raise ValueError('题目或训练范围已变化，请重新进入训练')
                entry = self.db.study_entry(card.entry_source,card.entry_id)
                if not entry or (context_id and not context_id.startswith(holdouts.PREFIX)
                                 and not any(c.id==context_id for c in entry.contexts)):
                    raise ValueError('例句已变化，请重新进入训练')
                options['is_retest'] = turn['is_retest']
                options['retest_reason'] = 'l2_hint' if turn['is_retest'] else None
                if turn.get('resumed'):
                    # The reopened page clock cannot establish a fast first keystroke.
                    options['ttfk_ms'] = None
            if not turn:
                turn = new_turn(card_id,context_id,mode,options.get('is_retest',False))
            # The bridge is fetched and recorded atomically, not reported by the client.
            options['used_bridge'] = 'bridge' in turn['aids']
            for name,aid in [('used_audio','audio'),('used_chinese','zh'),('pasted','paste'),('used_text','text')]:
                if options.get(name):
                    self._add_aid(conn,turn,aid)
                options[name] = aid in turn['aids']
            if hint_level in (1,2):
                self._add_aid(conn,turn,'letters' if hint_level==2 else 'text')
            hint_level = max(hint_level,turn['hint_level'])
            options['attempt_number'] = max(options.get('attempt_number',1),turn['attempt_number'])
            predicted = None
            if card.fsrs_state.get('last_review') and card.fsrs_state.get('stability'):
                predicted = self._fsrs(self.db.get_settings()).get_retrievability(card)
            same_prompt = (turn['context_id'], turn['mode']) == (context_id, mode)
            options['synonym_streak'] = turn.get('synonym_streak', 0) if same_prompt else 0
            result = self._grade_answer(card_id,context_id,mode,user_answers,hint_level,**options)
            retry = result['grade']['free_retry']
            record(conn,card,'attempt',turn['question_id'],verdict=result['grade']['verdict'],
                   holdout=(context_id or '').startswith(holdouts.PREFIX),
                   number=options['attempt_number'],mode=mode,stage=turn.get('stage',card.stage),context=context_id,
                   resumed=turn.get('resumed',False),
                   hint=hint_level, aids=sorted(turn['aids']),retest=turn['is_retest'],queued=result['queued_retest'],
                   predicted=predicted,previous_context=card.last_context_id,diagnostics=result['grade']['diagnostics'],
                   log=result['log_id'],rating=result.get('rating'),ttfk=options.get('ttfk_ms'),
                   duration=options.get('active_duration_ms'),idle=options.get('was_idle',False),
                   independent=result.get('recall',{}).get('independent',False),reveal=options.get('reveal',False))
            if retry:
                turn['submission_id'] = result['next_submission_id'] = uuid.uuid4().hex
                turn['attempt_number'] = options['attempt_number']+1
                turn['synonym_streak'] = (options['synonym_streak'] + 1
                                          if result['grade']['verdict'] == 'valid_synonym' else 0)
                turn['hint_level'] = hint_level
                save_turn(conn,turn)
            else:
                conn.execute('DELETE FROM study_turns WHERE card_id=?',(card_id,))
            if submission_id:
                self._save_receipt(conn, submission_id, card_id, fingerprint, result)
            return result
