"""Transactional calibration, independent verification and reversible scheduling changes."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.core import placement_backup
from app.core.models import CardRecord
from app.core.scheduler import parse_utc
from app.core.training import encode

VERIFY_DAYS = {'exact': 7, 'synonym': 4, 'typo': 4, 'assisted': 2, 'form_slip': 1}


def backup(db, run):
    name = run.get('backup', '')
    if name and name.startswith('before-placement-') and Path(name).name == name:
        folder = db.user_db_path.parent / 'backups' / name
        if all((folder / f).is_file() for f in ('user.db', 'relations.db')):
            return
    run['backup'] = Path(placement_backup.snapshot(db, run['id'])).name


def pending(conn, cid):
    row = conn.execute('SELECT due_at,payload FROM placement_pending WHERE card_id=?', (cid,)).fetchone()
    return dict(row) if row else None


def set_pending(conn, cid, value):
    if value:
        conn.execute('INSERT OR REPLACE INTO placement_pending VALUES(?,?,?)',
                     (cid, value['due_at'], value['payload']))
    else:
        conn.execute('DELETE FROM placement_pending WHERE card_id=?', (cid,))


def clear_turn(session, conn, cid):
    conn.execute('DELETE FROM study_turns WHERE card_id=?', (cid,))
    session._retest_queue = [r for r in session._retest_queue if r.card_id != cid]


def unchanged(session, conn, run, q):
    card = session.db.get_card(q['card_id'])
    if (not card or card.lang != run['lang'] or card.card_type != 'concept_recall'
            or card.lifecycle_state not in ('active', 'new') or card.updated_at != q['updated_at']
            or pending(conn, card.card_id) != q['pending']):
        return None
    turn = conn.execute('SELECT payload FROM study_turns WHERE card_id=?', (card.card_id,)).fetchone()
    if (turn[0] if turn else None) != q.get('turn'):
        return None
    return card


def calibrate(session, conn, run, q):
    """Apply exactly one confirmed observation. No formal log, stage credit or daily encoding."""
    card = unchanged(session, conn, run, q)
    if not card:
        run['skipped'] += 1
        return
    cid = card.card_id
    db = session.db
    verdict = q['feedback']['verdict']
    verify = run['mode'] == 'verify'
    if bool(q['pending']) != verify:
        return
    new = card.lifecycle_state == 'new'
    if new and not verify and verdict not in VERIFY_DAYS:
        return  # Still an ordinary Stage 0 candidate.
    if not new and verdict in ('exact', 'synonym', 'typo'):
        return  # A non-due check must not erase a better formal schedule.
    backup(db, run)
    before = card.model_dump()
    now = datetime.now(timezone.utc)
    cfg = db.get_settings()
    engine = session._fsrs(cfg)
    wait = None
    if new:
        if verify and verdict == 'exact':
            # A repeated sentence is weaker evidence than transfer to a new one.
            days = 21 if q['transfer'] else 7
            tier, stage = card.unlocked_tier, card.stage
            engine.apply_manual_familiarity(card, cfg, custom_days=days, now=now)
            card.unlocked_tier, card.stage = tier, stage
        elif verdict in VERIFY_DAYS:
            due = now + timedelta(days=VERIFY_DAYS[verdict])
            reference = {k: q[k] for k in ('book_id', 'context_id', 'usage_id', 'sentence')}
            wait = dict(due_at=due.isoformat(), payload=encode(dict(reference, source_run=run['id'])))
        # A failed verification drops the reservation and leaves Stage 0 intact.
    elif verdict in ('form_slip', 'assisted'):
        due = now + timedelta(days=1 if verdict == 'form_slip' else 2)
        if card.due_at:
            due = min(due, parse_utc(card.due_at))
        card.due_at = due.isoformat()
        card.fsrs_state['due'] = card.due_at
    else:
        engine.apply_manual_familiarity(card, cfg, custom_days=.5, now=now)
    card.last_context_id = q['context_id']
    clear_turn(session, conn, cid)
    db.update_card(card)
    set_pending(conn, cid, wait)
    change = dict(before=before, pending=q['pending'], after_stamp=card.updated_at,
                  after_pending=wait, source=run['mode'])
    conn.execute('INSERT INTO placement_changes VALUES(?,?,?)', (run['id'], cid, encode(change)))
    run['changes'] += 1


def undo(session, conn, run):
    if run.get('undone') or not run['changes']:
        return
    backup(session.db, run)
    for cid, payload in conn.execute('SELECT card_id,payload FROM placement_changes WHERE run_id=?', (run['id'],)):
        change = json.loads(payload)
        current = session.db.get_card(cid)
        if (not current or current.lang != run['lang'] or current.updated_at != change['after_stamp']
                or pending(conn, cid) != change['after_pending']
                or conn.execute('SELECT 1 FROM study_turns WHERE card_id=?', (cid,)).fetchone()):
            run['skipped'] += 1
            continue
        card = CardRecord.model_validate(change['before'])
        if card.card_id != cid or card.lang != current.lang or card.card_type != 'concept_recall':
            raise ValueError('撤销记录与原卡不匹配')
        clear_turn(session, conn, cid)
        session.db.update_card(card)
        set_pending(conn, cid, change['pending'])
        run['changes'] -= 1
    run['undone'] = True
