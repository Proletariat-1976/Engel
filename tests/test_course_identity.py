"""Course import safety, using only the throwaway profile from conftest."""
import json

import pytest

from app.core import catalog, exchange, training
from app.core.database import DatabaseManager
from app.core.session import SessionManager


@pytest.fixture
def db():
    result = DatabaseManager()
    result.init_all()
    return result


def example(sentence, translation='一起玩。'):
    return dict(sentence=sentence, target_form='play', blank_answers=['play'], translation_zh=translation)


def sense(uid='games', gloss='玩游戏', sentence='We ___ games.', **extra):
    return dict(lang='en', headword='play', pos='v.', sense_uid=uid, sense_key='basic_v',
                entry_type='word_sense', gloss_zh=gloss, contexts=[example(sentence)], **extra)


def package(*items, source='example:course'):
    meta = dict(lang='en', book_uid=source, title='Course', course_schema='four-plus-one-v1')
    return dict(raw_text='', default_lang='en', decoded=(meta, list(items)))


def study(db, eid):
    card = db.get_card_by_entry('custom', eid, 'concept_recall')
    context = db.study_entry('custom', eid).contexts[0]
    SessionManager(db).submit_answer(card.card_id, context.id, 'cloze', ['play'])
    return db.get_card(card.card_id), db.get_latest_review_log_for_card(card.card_id)


def test_same_key_in_packet_and_across_books_is_not_equivalence(db):
    a, b = db.save_book('en', 'A'), db.save_book('en', 'B')
    games = sense()
    violin = sense('violin', '演奏', 'I ___ the violin.')
    req = package(games, violin)
    preview = catalog.preview(db, book_id=a, **req)
    assert [e['_pick'] for e in preview['entries']] == ['new', 'new']
    assert not preview['duplicates']
    out = catalog.commit(db, book_id=a, **req, fingerprint=preview['fingerprint'])
    assert out['imported_count'] == 2 and out['skipped_duplicates'] == 0
    game_id, violin_id = out['created_ids']
    card, log = study(db, game_id)
    assert log and card.reps == 1
    assert db.get_card_by_entry('custom', violin_id, 'concept_recall').reps == 0
    assert catalog.commit(db, book_id=a, **req)['imported_count'] == 0
    third = package(dict(violin, sense_uid='music'), source='other')
    row, = catalog.preview(db, book_id=b, **third)['entries']
    assert row['_pick'] == 'new' and not row['_is_duplicate'] and not row['_choices']
    result = catalog.commit(db, book_id=b, **third)
    db.save_book('en', 'A', a, False)
    eid, = result['created_ids']
    assert db.study_entry('custom', eid).gloss_zh == '演奏'
    assert db.get_card_by_entry('custom', eid, 'concept_recall').reps == 0
    assert db.get_card(card.card_id) == card
    with db._connect_user() as conn:
        assert not conn.execute('SELECT * FROM sense_aliases').fetchone()


@pytest.mark.parametrize('changed', [dict(sense_key='music'), dict(pos='n.'), dict(entry_type='chunk'),
                                     dict(gloss_zh='演奏'), dict(gloss_zh='玩游戏；演奏'), dict(gloss_l2='Perform music.')])
def test_reusing_uid_for_changed_objective_is_blocked_and_cannot_be_forced(db, changed):
    original = sense(gloss_l2='Take part in a game.')
    eid, = catalog.commit(db, **package(original))['created_ids']
    old = db.get_entry('custom', eid)
    req = package(dict(original, contexts=[example('I ___ the violin.')], **changed))
    preview = catalog.preview(db, **req)
    row, = preview['entries']
    assert row['_blocked'] and row['_pick'] is None and not row['_choices'] and row['_conflicts']
    assert preview['blocked_count'] == 1 and not row['_is_duplicate']
    with pytest.raises(ValueError, match='身份冲突'):
        catalog.commit(db, **req, selections={'0': ['games']}, fingerprint=preview['fingerprint'])
    out = catalog.commit(db, **req)
    assert out['blocked_count'] == 1 and not out['updated_count'] and not out['imported_count']
    assert db.get_entry('custom', eid) == old


@pytest.mark.parametrize("case", ["same", "other", "annotated", "reworded", "member_removed"])
def test_course_reinstall_reuses_only_pristine_orphaned_examples(db, case):
    book = db.save_book("en", "Old")
    original = package(sense())
    eid, = catalog.commit(db, book_id=book, **original)["created_ids"]
    card, log = study(db, eid)
    ctx, = db.study_entry("custom", eid).contexts
    if case == "annotated":
        db.add_synonym_whitelist(ctx.id, "compete")
    if case == "member_removed":
        db.set_membership(book, "custom", eid, False)
    else:
        db.delete_book(book)
    req = package(sense(),source="other") if case == "other" else original
    if case == "reworded":
        req = package(sense(sentence="We ___ outdoors."))
    new = db.save_book("en", "New")
    preview = catalog.preview(db, book_id=new, **req)
    result = catalog.commit(db, book_id=new, fingerprint=preview["fingerprint"], **req)
    assert result["added_examples"] == int(case != "same")
    assert result["restored_examples"] == int(case == "same")
    saved, = catalog.export_data(db, new)[1][0]["contexts"]
    assert (saved["id"] == ctx.id) == (case == "same")
    assert db.get_card(card.card_id) == card and db.get_latest_review_log_for_card(card.card_id) == log


def test_revision_snapshot_log_preservation_and_rollback(db):
    book = db.save_book('en', 'A')
    old = package(sense())
    eid, = catalog.commit(db, book_id=book, **old)['created_ids']
    card, log = study(db, eid)
    first, = db.study_entry('custom', eid).contexts
    req = package(sense(sentence='They ___ chess.', gloss_l2='Take part in a game.'))
    preview = catalog.preview(db, book_id=book, **req)
    assert preview['entries'][0]['_example_changes'] == dict(retire=1, restore=0, add=1)
    for i in range(2):
        result = catalog.commit(db, book_id=book, **req)
        assert result['retired_examples'] == result['added_examples'] == 1-i
        assert result['updated_count'] == 1-i
        updated = db.study_entry('custom', eid)
        assert updated.gloss_l2 and [c.sentence for c in updated.contexts] == ['They ___ chess.']
        assert [c['sentence'] for c in catalog.export_data(db, book)[1][0]['contexts']] == ['They ___ chess.']
        assert db.get_card(card.card_id) == card and db.get_latest_review_log_for_card(card.card_id) == log
        assert db.context_exists(first.id)
    back = catalog.commit(db, book_id=book, **old)
    assert back['restored_examples'] == 1 and not back['added_examples']
    assert db.study_entry('custom', eid).contexts == [first]
    assert db.get_latest_review_log_for_card(card.card_id) == log


def test_preserve_user_changes_other_books_and_reject_stale_plan(db):
    a, b = db.save_book('en', 'A'), db.save_book('en', 'B')
    eid, = catalog.commit(db, book_id=a, **package(sense()))['created_ids']
    catalog.commit(db, book_id=b, **package(sense(sentence='Others ___ here.')))
    req = package(sense(sentence='They ___ together.', ipa='/pleɪ/'))
    preview = catalog.preview(db, book_id=a, **req)
    first = catalog.export_data(db, a)[1][0]['contexts'][0]
    db.add_synonym_whitelist(first['id'], 'compete')
    with pytest.raises(ValueError, match='重新预览'):
        catalog.commit(db, book_id=a, **req, fingerprint=preview['fingerprint'])
    with db._connect_user(write=True) as conn:
        conn.execute('UPDATE custom_entries SET ipa=? WHERE id=?', ('我的读音', eid))
    db.add_extra_context('custom', eid, example('We ___ at home.'), book_id=a)
    plan = catalog.preview(db, book_id=a, **req)
    assert plan['entries'][0]['_conflicts'] and not plan['blocked_count']
    assert catalog.commit(db, book_id=a, **req)['retired_examples'] == 0
    db.save_book('en', 'B', b, False)
    updated = db.study_entry('custom', eid)
    assert updated.ipa == '我的读音'
    assert {c.sentence for c in updated.contexts} == {'We ___ games.', 'We ___ at home.', 'They ___ together.'}
    assert 'compete' in next(c for c in updated.contexts if c.id == first['id']).valid_synonyms
    assert [c['sentence'] for c in catalog.export_data(db, b)[1][0]['contexts']] == ['Others ___ here.']


def test_holdout_is_fingerprinted_not_previewed_and_rolls_back_on_failure(db):
    book = db.save_book('en', 'A')
    req = package(sense(holdout=example('A secret ___ test.')))
    plan = catalog.preview(db, book_id=book, **req)
    assert 'secret' not in json.dumps(plan)
    raw = catalog.preview(db, json.dumps(req['decoded'][1]), 'en')
    assert raw['errors'] and not raw['entries'] and 'secret' not in json.dumps(raw)
    outline = exchange.encode_txt(*req['decoded'])
    assert 'secret' not in outline and not catalog.preview(db, outline, 'en')['warnings']
    new = package(sense(holdout=example('A different ___ test.')))
    with pytest.raises(ValueError, match='重新预览'):
        catalog.commit(db, book_id=book, **new, fingerprint=plan['fingerprint'])
    eid, = catalog.commit(db, book_id=book, **req, fingerprint=plan['fingerprint'])['created_ids']
    assert 'secret' not in db.study_entry('custom', eid).model_dump_json()
    before = catalog.export_data(db, book)
    assert before[1][0]['holdout'] == example('A secret ___ test.')
    bad = package(sense(sentence='They ___ chess.', holdout=example('No blank.')))
    with pytest.raises(ValueError):
        catalog.commit(db, book_id=book, **bad)
    assert catalog.export_data(db, book) == before


def test_open_question_protects_material_until_submission(db):
    eid, = catalog.commit(db, **package(sense()))['created_ids']
    card = db.get_card_by_entry('custom', eid, 'concept_recall')
    first, = db.study_entry('custom', eid).contexts
    req = package(sense(sentence='They ___ chess.'))
    preview = catalog.preview(db, **req)
    with db._connect_user(write=True) as conn:
        training.save_turn(conn, training.new_turn(card.card_id, first.id, 'cloze'))
    with pytest.raises(ValueError, match='重新预览'):
        catalog.commit(db, **req, fingerprint=preview['fingerprint'])
    assert catalog.commit(db, **req)['blocked_count'] == 1
    assert db.study_entry('custom', eid).contexts == [first]
    study(db, eid)
    assert catalog.commit(db, **req)['retired_examples'] == 1


def test_explicit_json_ids_and_implicit_personal_text(db):
    rows = [sense(), sense('violin', '演奏', 'I ___ the violin.')]
    assert catalog.commit(db, json.dumps(rows), 'en')['imported_count'] == 2
    assert catalog.commit(db, 'play | 玩游戏', 'en')['imported_count'] == 0
    assert catalog.commit(db, '# 义项标识: games\nplay | 玩游戏', 'en')['blocked_count'] == 0
    with pytest.raises(ValueError, match='重复'):
        catalog.preview(db, json.dumps([rows[0], rows[0]]), 'en')
    with pytest.raises(ValueError, match='例句重复'):
        catalog.preview(db, **package(dict(sense('duplicate'), contexts=rows[0]['contexts'] * 2)))
    with db._connect_user(write=True) as conn:
        conn.execute("INSERT INTO sense_aliases VALUES ('accidental','games')")
    assert catalog.commit(db, **package(sense('accidental')))['blocked_count'] == 1
