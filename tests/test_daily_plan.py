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


def submit(sm, word, lang='en', **kwargs):
    cue = sm.next_item(lang=lang)['cue']
    return sm.submit_answer(**{k: cue[k] for k in ('card_id', 'context_id', 'mode', 'question_id', 'submission_id')},
                            user_answers=[word] if isinstance(word, str) else word, **kwargs)


def add_form(db, minutes=-60, lang='de'):
    if lang == 'de':
        word = 'finden'
        morph = dict(verb_class='strong', infinitive=word, pres_3sg='findet', praeteritum='fand',
                     perfekt_aux='hat', partizip_ii='gefunden')
    else:
        word = 'find'
        morph = dict(verb_class='irregular', past='found', past_participle='found')
    entry, _ = db.create_custom_entry(dict(lang=lang, headword=word, gloss_zh='找到', pos='verb', morphology=morph))
    due = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()
    return db.ensure_card(entry.entry_source, entry.id, lang, 'form_drill', due_at=due)


def test_form_and_concept_share_slots_in_due_order(study):
    db, sm = study
    form = add_form(db)
    first = add(db, 'heute', -90, 'de')
    last = add(db, 'gut', -30, 'de')
    assert sm.next_item(lang='de')['cue']['card_id'] == first
    submit(sm, 'heute', 'de')
    done = sm.next_item(lang='de')
    s = done['queue_summary']
    assert done['status'] == 'done' and db.get_card(form.card_id) == form
    assert (s['due_words'], s['due_forms'], s['deferred_reviews'], s['actionable_now']) == (1, 1, 2, 0)
    plan(db, limit=2)
    item = sm.next_item(lang='de')
    assert item['cue']['card_id'] == form.card_id
    assert [text for _, text, kind in sm.audio_lookahead(item, db.get_settings()) if kind == 'word'] == ['finden']
    assert submit(sm, ['findet', 'fand', 'hat gefunden'], 'de')['rating'] == 3
    done = SessionManager(db).next_item(lang='de')
    assert done['status'] == 'done' and done['queue_summary']['reviewed_today'] == 2
    assert sm.get_queue_summary(lang='en')['review_remaining'] == 2
    plan(db, 'due', 0)
    assert sm.next_item(lang='de')['cue']['card_id'] == last


def test_form_pauses_at_zero_and_correction_uses_no_extra_slot(study):
    db, sm = study
    form = add_form(db, lang='en')
    add(db, 'garden', -10)
    turn = sm.next_item(lang='en')['cue']
    plan(db, limit=0)
    assert SessionManager(db).next_item(lang='en')['status'] == 'done'
    plan(db)
    assert sm.next_item(lang='en')['cue']['question_id'] == turn['question_id']
    submit(sm, ['', ''], reveal=True)
    retry = sm.next_item(lang='en')
    assert retry['cue']['card_id'] == form.card_id and retry['queue_summary']['review_remaining'] == 0
    assert retry['queue_summary']['pending_corrections'] == retry['queue_summary']['actionable_now'] == 1
    submit(sm, ['found', 'found'])
    done = sm.next_item(lang='en')
    assert done['status'] == 'done'
    s = done['queue_summary']
    assert (s['reviewed_today'], s['reviews_today'], s['deferred_reviews']) == (1, 2, 1)


def test_form_retest_reserves_target_slot_before_commit(study):
    db, sm = study
    plan(db, 'target', 1)
    form = add_form(db)
    add(db, 'gut', 300, 'de')
    assert sm.get_queue_summary(lang='de')['early_reviews'] == 0
    answers = ['findet', 'fand', 'hat gefunden']
    assert submit(sm, answers, 'de', hint_level=2)['queued_retest']
    sm = SessionManager(db)
    item = sm.next_item(lang='de')
    assert item['cue']['is_retest'] and item['cue']['card_id'] == form.card_id
    s = item['queue_summary']
    assert (s['reserved_reviews'], s['review_remaining'], s['early_reviews']) == (1, 0, 0)
    assert (s['pending_corrections'], s['in_session_retests'], s['actionable_now']) == (0, 1, 1)
    submit(sm, answers, 'de')
    assert sm.get_queue_summary(lang='de')['reviewed_today'] == 1


def test_target_does_not_pull_forward_future_forms(study):
    db, sm = study
    plan(db, 'target', 2)
    form = add_form(db, minutes=3)
    form.reps = 1
    db.update_card(form)
    assert sm.next_item(lang='de')['status'] == 'done'
    assert sm.get_queue_summary(lang='de')['early_reviews'] == 0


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
    summary = sm.get_queue_summary(lang='en')
    assert summary['pending_corrections'] == summary['actionable_now'] == 1
    assert sm.next_item(lang='en')['cue']['card_id'] == cid
    submit(sm, 'apple')
    done = sm.next_item(lang='en')
    assert done['status'] == 'done' and done['queue_summary']['reviewed_today'] == 1
    assert done['queue_summary']['reviews_today'] == 2


def test_missed_new_words_count_until_corrected_even_when_quotas_are_full(study):
    db, sm = study
    plan(db, new=5)
    add(db, 'road', -60)
    submit(sm, 'road')
    words = {add(db, word): word for word in ('lake', 'tree', 'pond', 'sky', 'cloud')}
    for cid in words:
        sm.complete_stage0(cid)
    for i in range(5):
        submit(sm, '', reveal=True)
        s = sm.get_queue_summary(lang='en')
        assert (s['ready_stage0'], s['pending_corrections'], s['actionable_now']) == (4-i, i+1, 5)
        assert (s['introduced_today'], s['reviewed_today'], s['review_remaining']) == (5, 1, 0)
        assert s['due_reviews'] == 0  # None of the five-minute steps has elapsed.
    assert sm.get_queue_summary(lang='de')['pending_corrections'] == 0

    # A step crossing its due time must move neither the total nor the quota.
    card = db.get_card(next(iter(words)))
    card.due_at = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    db.update_card(card)
    sm = SessionManager(db)
    s = sm.get_queue_summary(lang='en')
    assert (s['due_reviews'], s['pending_corrections'], s['actionable_now']) == (1, 5, 5)
    submit(sm, '', reveal=True)  # Another lapse on the same card still counts once.
    for remaining in range(5, 0, -1):
        item = sm.next_item(lang='en')
        s = item['queue_summary']
        assert s['actionable_now'] == s['pending_corrections'] == remaining
        submit(sm, words[item['cue']['card_id']])
    done = sm.next_item(lang='en')
    assert done['status'] == 'done'
    s = done['queue_summary']
    assert (s['pending_corrections'], s['actionable_now'], s['reviewed_today']) == (0, 0, 1)


def test_correction_count_follows_rating_override_and_suspension(study):
    db, sm = study
    plan(db, 'due')
    cid = add(db, 'garden', -60)
    result = submit(sm, 'garden')
    for rating, expected in [(1, 1), (3, 0), (1, 1)]:
        sm.override_review_rating(result['log_id'], rating)
        s = sm.get_queue_summary(lang='en')
        assert s['pending_corrections'] == s['actionable_now'] == expected
    sm.set_card_suspended(cid, True)
    assert sm.get_queue_summary(lang='en')['pending_corrections'] == 0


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
