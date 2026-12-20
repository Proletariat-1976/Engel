"""Exchange and first-exposure checks with real temporary SQLite profiles."""
from datetime import datetime, timedelta, timezone

import pytest

from app.core import archive, catalog, exchange, holdouts, training
from app.core.database import DatabaseManager
from app.core.practice import Practice, PracticeRequest
from app.core.session import SessionManager


def example(text, answer='garden'):
    return dict(sentence=text, target_form=answer, blank_answers=[answer], translation_zh='花园里的花。')


def package():
    meta = dict(title='test', book_uid='test:course', lang='en', course_schema=holdouts.COURSE_SCHEMA)
    item = dict(lang='en', sense_uid='test:garden', headword='garden', pos='n.', gloss_zh='花园',
                gloss_l2='a place to grow flowers', cefr_level='A1', sense_key='flowers',
                contexts=[example(x) for x in ('The ___ is green.', 'We have a big ___.',
                          'Look at my ___.', 'I love this ___.')],
                holdout=example('A rabbit is in the ___.'))
    return meta, [item]


@pytest.fixture
def installed(tmp_path):
    db = DatabaseManager(seeds_dir=tmp_path/'empty')
    db.init_all()
    book = db.save_book('en', 'Test')
    decoded = exchange.decode_book(exchange.encode_book(*package()))
    preview = catalog.preview(db, '', 'en', book, decoded=decoded)
    assert 'rabbit' not in str(preview)
    eid, = catalog.commit(db, '', 'en', book, decoded=decoded, fingerprint=preview['fingerprint'])['created_ids']
    card = db.get_card_by_entry('custom', eid, 'concept_recall')
    return db, book, card


def schedule(db, card, days, offset=-1):
    now = datetime.now(timezone.utc)
    due = now + timedelta(seconds=offset)
    sm = SessionManager(db)
    sm.set_card_familiarity(card.card_id, custom_days=days)
    updated = db.get_card(card.card_id)
    updated.stage = 3
    updated.due_at = updated.fsrs_state['due'] = due.isoformat()
    updated.fsrs_state['last_review'] = (due - timedelta(days=days)).isoformat()
    db.update_card(updated)
    return sm


def answer(cue, text='garden'):
    return dict(user_answers=[text], **{k: cue[k] for k in
                ('card_id','context_id','mode','question_id','submission_id')})


def test_hidden_everywhere_until_real_due_and_survives_export(installed):
    db, book, card = installed
    sm = SessionManager(db)
    assert 'rabbit' not in str(sm.next_item(lang='en'))
    assert 'rabbit' not in str(db.library_page('en'))
    assert 'rabbit' not in str(Practice(db).start(PracticeRequest(lang='en', scope='all')))
    assert 'rabbit' not in str(sm.get_stage0_card_preview(card.card_id))
    assert len(db.study_entry('custom', card.entry_id).contexts) == 4
    out = exchange.decode_book(exchange.encode_book(*catalog.export_data(db, book)))
    assert out[1][0]['holdout'] == package()[1][0]['holdout']
    sm.set_card_familiarity(card.card_id, preset='mastered_90d')
    manual = db.get_card(card.card_id)
    assert holdouts.mastered_due(manual, datetime.fromisoformat(manual.due_at))
    assert sm.next_item(lang='en')['status'] == 'done'
    # Less than 10 minutes early is an ordinary learn-ahead cue, never a holdout.
    assert not schedule(db, card, 90, 120).next_item(lang='en')['cue']['is_holdout']
    assert not schedule(db, card, 89, -864000).next_item(lang='en')['cue']['is_holdout']


def test_holdout_once_across_retry_resume_duplicate_and_reset(installed):
    db, book, card = installed
    sm = schedule(db, card, 90)
    cue = sm.next_item(lang='en')['cue']
    assert cue['is_holdout'] and cue['mode'] == 'cloze' and 'rabbit' in str(cue['sentence_parts'])
    assert 'garden' not in str(cue['sentence_parts'])
    typo = sm.submit_answer(**answer(cue, 'gaden'))
    assert typo['grade']['free_retry'] and not typo['grade']['diff_spans'] and not typo['grade']['expected_answers']
    sm = SessionManager(db)
    resumed = sm.next_item(lang='en')['cue']
    assert resumed['is_holdout'] and resumed['question_id'] == cue['question_id']
    assert resumed['attempt_number'] == 2
    result = sm.submit_answer(**answer(resumed))
    assert result['committed'] and result['recall']['holdout'] and not result['recall']['independent']
    assert 'rabbit' in result['reveal_info']['sentence_filled']
    assert sm.submit_answer(**answer(resumed)) == result
    assert training.recent_recall(db,'en')['holdout'] == dict(total=1, independent=0)
    assert catalog.commit(db, '', 'en', book, decoded=package())['imported_count'] == 0
    sm.set_card_familiarity(card.card_id, preset='reset')
    assert not schedule(db, card, 110).next_item(lang='en')['cue']['is_holdout']


def test_holdout_first_try_and_disabled_book(installed):
    db, book, card = installed
    other = db.save_book('en', 'Other')
    db.set_membership(other, 'custom', card.entry_id, True)
    db.save_book('en','Test',book,False)
    assert not schedule(db, card, 100).next_item(lang='en')['cue']['is_holdout']
    db.save_book('en','Test',book,True,level='B1')
    assert not schedule(db, card, 100).next_item(lang='en')['cue']['is_holdout']
    db.save_book('en','Test',book,True,level='A1')
    sm = schedule(db, card, 100)
    cue = sm.next_item(lang='en')['cue']
    assert cue['is_holdout']
    db.save_book('en','Test',book,False)
    with pytest.raises(ValueError):
        sm.submit_answer(**answer(cue))
    assert not sm.next_item(lang='en')['cue']['is_holdout']


def test_first_try_and_hint_retest_are_distinct(installed):
    db, _, card = installed
    sm = schedule(db, card, 90)
    cue = sm.next_item(lang='en')['cue']
    hint = sm.request_hint(card.card_id, cue['context_id'], 'cloze', 2, question_id=cue['question_id'])['cue']
    assert hint['is_holdout'] and hint['context_id'] == cue['context_id']
    assert sm.submit_answer(**answer(hint))['queued_retest']
    again = sm.next_item(lang='en')['cue']
    assert again['is_retest'] and not again['is_holdout'] and 'rabbit' not in str(again)
    assert not sm.submit_answer(**answer(again))['recall']['independent']
    assert training.recent_recall(db,'en')['holdout'] == dict(total=1, independent=0)


def test_first_independent_attempt_is_reported(installed):
    db, _, card = installed
    sm = schedule(db, card, 90)
    cue = sm.next_item(lang='en')['cue']
    assert sm.submit_answer(**answer(cue))['recall']['independent']
    assert training.recent_recall(db,'en')['holdout'] == dict(total=1, independent=1)


def test_archive_preserves_unfinished_and_completed_exposure(installed, tmp_path):
    db, _, card = installed
    sm = schedule(db, card, 90)
    cue = sm.next_item(lang='en')['cue']
    assert cue['is_holdout']
    for i in range(2):
        copy = DatabaseManager(tmp_path/f'seed{i}.db', tmp_path/f'user{i}.db', tmp_path/'empty')
        copy.init_all()
        with archive.export(db) as saved:
            archive.restore(copy, saved)
        db = copy
        if not i:
            sm = SessionManager(db)
            resumed = sm.next_item(lang='en')['cue']
            assert resumed['is_holdout'] and resumed['question_id'] == cue['question_id']
            assert sm.submit_answer(**answer(resumed))['committed']
    assert not schedule(db, card, 95).next_item(lang='en')['cue']['is_holdout']


def test_holdout_only_update_counts_and_retired_prompt_is_not_fresh(installed):
    db, book, card = installed
    meta, rows = package()
    rows[0]['holdout'] = example('A gate leads to the ___.')
    for expected in [1, 0]:
        assert catalog.commit(db, '', 'en', book, decoded=(meta, rows))['updated_count'] == expected
    rows[0]['holdout'] = rows[0]['contexts'].pop()
    rows[0]['contexts'].append(example('This ___ has a pond.'))
    assert catalog.commit(db, '', 'en', book, decoded=(meta, rows))['retired_examples'] == 1
    assert not schedule(db, card, 91).next_item(lang='en')['cue']['is_holdout']


@pytest.mark.parametrize('other', [example('A rabbit is in the ___!', 'yard'),
                                   example('A ___ is in the garden.', 'rabbit')])
def test_cross_sense_reuse_blocked(other):
    meta, rows = package()
    rows.append(dict(rows[0], sense_uid='other', contexts=[other]))
    rows[1].pop('holdout')
    with pytest.raises(ValueError, match='留出题'):
        exchange.encode_book(meta, rows)
