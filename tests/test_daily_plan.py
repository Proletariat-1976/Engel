"""Daily plan decisions through the same persistent session as the desktop."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.core.database import DatabaseManager, local_day_start_utc_iso
from app.core.models import AppSettings
from app.core.session import SessionManager


@pytest.fixture
def study(tmp_path):
    db = DatabaseManager(seeds_dir=tmp_path / 'empty')
    db.init_all()
    plan(db)
    return db, SessionManager(db)


def plan(db, mode='cap', limit=1, new=0):
    db.save_settings(AppSettings(daily_new_limit=new, daily_review_mode=mode,
                                 daily_review_limit=limit))


def add(db, word, minutes=None, lang='en', book=None):
    _, card = db.create_custom_entry(dict(lang=lang, headword=word, gloss_zh='测试',
        contexts=[dict(sentence='See ___.', target_form=word)]), book_id=book)
    if minutes is not None:
        card.lifecycle_state = 'active'
        card.reps = 1
        card.due_at = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()
        db.update_card(card)
    return card.card_id


def submit(sm, word, **kwargs):
    cue = sm.next_item(lang='en')['cue']
    return sm.submit_answer(**{k: cue[k] for k in ('card_id', 'context_id', 'mode', 'question_id', 'submission_id')},
                            user_answers=[word], **kwargs)


def test_cap_preserves_due_dates_and_allows_new_words(study):
    db, sm = study
    plan(db, new=1)
    first = add(db, 'apple', -100)
    later = add(db, 'garden', -40)
    original = db.get_card(later)
    new = add(db, 'lake')
    assert sm.next_item(lang='en')['cue']['card_id'] == first
    submit(sm, 'apple')
    item = SessionManager(db).next_item(lang='en')
    assert item['cue']['card_id'] == new and item['queue_summary']['deferred_reviews'] == 1
    sm.complete_stage0(new)
    assert sm.get_queue_summary(lang='en')['ready_stage0'] == 1
    submit(sm, 'lake')
    done = sm.next_item(lang='en')
    assert done['status'] == 'done' and db.get_card(later) == original
    s = done['queue_summary']
    assert (s['introduced_today'], s['reviewed_today'], s['reviews_today'], s['actionable_now']) == (1, 1, 2, 0)
    plan(db, limit=2)
    assert sm.next_item(lang='en')['cue']['card_id'] == later


def test_target_fills_nearest_eligible_words_once(study):
    db, sm = study
    plan(db, 'target', 5)
    add(db, 'apple', -60)
    far = add(db, 'garden', 3000)
    near = add(db, 'lake', 1000)
    add(db, 'banana')
    add(db, 'forest', 500, book=db.save_book('en', '暂停', enabled=False))
    sm.set_card_suspended(add(db, 'home', 600), True)
    c = db.get_card(add(db, 'sky', 700))
    c.buried_until = datetime.now().date().isoformat()
    db.update_card(c)
    s = sm.get_queue_summary(lang='en')
    assert (s['due_words'], s['early_reviews'], s['actionable_now']) == (1, 2, 3)
    submit(sm, 'apple')
    item = sm.next_item(lang='en')
    assert item['early_review'] and item['cue']['card_id'] == near and not item['cue']['is_holdout']
    submit(sm, 'lake')
    assert sm.next_item(lang='en')['cue']['card_id'] == far
    submit(sm, 'garden')
    item = sm.next_item(lang='en')
    assert item['status'] == 'done' and item['queue_summary']['review_remaining'] == 2


def test_zero_and_tightened_cap_preserve_open_turn(study):
    db, sm = study
    add(db, 'apple', -60)
    turn = sm.next_item(lang='en')['cue']
    plan(db, limit=0)
    assert SessionManager(db).next_item(lang='en')['status'] == 'done'
    plan(db, 'due', 0)
    assert sm.next_item(lang='en')['cue']['question_id'] == turn['question_id']


def test_early_turn_pauses_when_switching_to_due_only(study):
    db, sm = study
    plan(db, 'target', 1)
    add(db, 'apple', 1500)
    add(db, 'garden', 3000)
    turn = sm.next_item(lang='en')['cue']
    for mode in ('cap', 'due'):
        plan(db, mode, 1)
        assert SessionManager(db).next_item(lang='en')['status'] == 'done'
    plan(db, 'target', 1)
    resumed = sm.next_item(lang='en')
    assert resumed['early_review'] and resumed['cue']['question_id'] == turn['question_id']
    submit(sm, 'apple')
    assert sm.next_item(lang='en')['status'] == 'done'


def test_lapse_not_counted_twice_and_no_learn_ahead_bypass(study):
    db, sm = study
    cid = add(db, 'apple', -60)
    add(db, 'garden', 3)
    submit(sm, '', reveal=True)
    assert sm.next_item(lang='en')['cue']['card_id'] == cid
    submit(sm, 'apple')
    done = sm.next_item(lang='en')
    assert done['status'] == 'done' and done['queue_summary']['reviewed_today'] == 1
    assert done['queue_summary']['reviews_today'] == 2


@pytest.mark.parametrize('needs_correction', [False, True])
def test_zero_review_cap_still_allows_first_test(study, needs_correction):
    db, sm = study
    plan(db, 'cap', 0, new=1)
    due = add(db, 'apple', -60)
    new = add(db, 'lake')
    preview = sm.next_item(lang='en')
    assert preview['cue']['card_id'] == new
    sm.complete_stage0(new)
    assert sm.next_item(lang='en')['cue']['card_id'] == new
    if needs_correction:
        submit(sm, '', reveal=True)
        assert SessionManager(db).next_item(lang='en')['cue']['card_id'] == new
    submit(sm, 'lake')
    done = sm.next_item(lang='en')
    assert done['status'] == 'done'
    assert done['queue_summary']['reviews_today'] == 1 + int(needs_correction)
    assert done['queue_summary']['reviewed_today'] == 0
    assert done['queue_summary']['ready_stage0'] == 0
    assert done['queue_summary']['deferred_reviews'] == 1
    assert db.get_card(due).lifecycle_state == 'active'


def test_hint_reserves_last_slot(study):
    db, sm = study
    cid = add(db, 'apple', -60)
    add(db, 'garden', -30)
    assert submit(sm, 'apple', hint_level=2)['queued_retest']
    sm = SessionManager(db)
    item = sm.next_item(lang='en')
    assert item['queue_summary']['reserved_reviews'] == 1
    assert item['cue']['is_retest'] and item['cue']['card_id'] == cid
    submit(sm, 'apple')
    followup = sm.next_item(lang='en')
    assert followup['queue_summary']['reviewed_today'] == 1
    assert followup['queue_summary']['deferred_reviews'] == 1
    if followup['status'] == 'item':
        assert followup['cue']['card_id'] == cid
        submit(sm, 'apple')
    assert sm.next_item(lang='en')['status'] == 'done'


def test_local_day_and_language_boundaries(study):
    db, sm = study
    add(db, 'apple', -60)
    add(db, 'garden', -30)
    new = add(db, 'lake')
    plan(db, new=1)
    submit(sm, 'apple')
    sm.complete_stage0(new)
    assert sm.get_queue_summary(lang='de')['review_remaining'] == 1
    midnight = datetime.fromisoformat(local_day_start_utc_iso())
    with db._connect_user(write=True) as conn:
        conn.execute('UPDATE review_logs SET reviewed_at=?', (midnight.isoformat(),))
    assert sm.get_queue_summary(lang='en')['review_remaining'] == 0
    yesterday = (midnight - timedelta(seconds=1)).isoformat()
    with db._connect_user(write=True) as conn:
        conn.execute('UPDATE review_logs SET reviewed_at=?', (yesterday,))
        conn.execute('UPDATE cards SET encoded_at=? WHERE card_id=?', (yesterday, new))
    s = SessionManager(db).get_queue_summary(lang='en')
    assert (s['introduced_today'], s['reviewed_today'], s['review_remaining']) == (0, 0, 1)
    submit(sm, 'garden')
    submit(sm, 'lake')  # yesterday's preview still has its own first test
    assert sm.get_queue_summary(lang='en')['reviewed_today'] == 1


def test_settings_round_trip_and_validation(study):
    db, _ = study
    app = create_app(db=db, session_token='local')
    with TestClient(app, headers={'X-Engel-Token': 'local'}) as client:
        prefs = dict(daily_new_limit=23, daily_review_limit=70, daily_review_mode='target')
        client.put('/api/settings', json=prefs).raise_for_status()
        s = client.get('/api/cover?lang=en').raise_for_status().json()['queue_summary']
        assert prefs.items() <= s.items()
        for invalid in [dict(daily_review_limit=-1), dict(daily_review_limit=5001), dict(daily_review_mode='bad')]:
            assert client.put('/api/settings', json=invalid).status_code == 422
        assert db.get_settings().daily_review_limit == 70
