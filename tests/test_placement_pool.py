"""SQLite placement pools: install scope, ordinary prompts and shared progress."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from app.core import placement_pool as pp, usages
from app.core.database import DatabaseManager


@pytest.fixture
def db(tmp_path):
    db = DatabaseManager(seeds_dir=tmp_path / 'no-seeds')
    db.init_all()
    return db


def word(db, book, name='tea', level='A1', *, tier=0):
    return db.create_custom_entry(dict(lang='en', headword=name, cefr_level=level, gloss_zh='茶', pos='n.',
        contexts=[dict(sentence='We like ___.', target_form=name, inflection_tier=tier)]), book_id=book)


def test_installed_memberships_and_safe_disable(db):
    a = db.save_book('en', 'A1')
    b = db.save_book('en', 'Mixed')
    other = db.save_book('en', 'Off', enabled=False)
    rec = db.save_book('en', 'Read', study_mode='recognition')
    entry, tea = word(db, a)
    db.set_membership(b, 'custom', entry.id, True)
    db.add_extra_context('custom', entry.id, dict(sentence='They buy ___.', target_form='tea'), book_id=b)
    db.set_membership(rec, 'custom', entry.id, True)
    _, book = word(db, b, 'book', 'B1')
    _, off = word(db, other, 'coffee', 'A2')
    _, suspended = word(db, a, 'cup')
    suspended.lifecycle_state = 'suspended'
    db.update_card(suspended)
    db.create_custom_entry(dict(lang='en', headword='bare', gloss_zh='空', cefr_level='A1'))
    word(db, 'personal_en', 'locked', tier=2)
    with db.study_transaction() as conn:
        info = pp.inventory(db, 'en')
        assert info['levels'] == ['A1', 'A2', 'B1'] and info['new_count'] == 3
        assert {r['id'] for r in info['books']} == {a, b, other}
        items = pp.pool(db, 'en', 'placement', 'B1')
        assert len(items) == 3 and {r['card_id'] for r in items} == {tea.card_id, book.card_id, off.card_id}
        assert all(r['updated_at'] == db.get_card(r['card_id']).updated_at for r in items)
        assert pp.pool(db, 'en', 'screening', 'A2')[0]['book_id'] == other
        assert not pp.pool(db, 'de', 'screening') and not pp.pool(db, 'en', 'screening', book_id=rec)
        assert pp.pick(db, tea, rec) is None and pp.pick(db, suspended, a) is None
        assert pp.pick(db, tea, b)[1].sentence == 'They buy ___.'
        assert pp.pick(db, tea, b, context_id=entry.contexts[0].id) is None
        assert pp.disable_options(db, 'en', ['A1', 'A2', 'B1']) == [dict(id=a, title='A1')]
        conn.execute("UPDATE book_entries SET level='A1' WHERE book_id=?", (b,))
        assert pp.disable_options(db, 'en', ['A1']) == [dict(id=a, title='A1')]
        conn.execute('UPDATE books SET uninstalled=1 WHERE id=?', (other,))
        assert pp.pick(db, off, other) is None and pp.inventory(db, 'en')['new_count'] == 2


def test_recheck_due_and_pending_are_disjoint(db):
    book = db.save_book('en', 'Paused', enabled=False)
    now = datetime.now(timezone.utc)
    cards = [word(db, book, f'item{i}')[1] for i in range(5)]
    for card, days in zip(cards, [-1, 1, 91]):
        card.lifecycle_state = 'active'
        card.fsrs_state = {'last_review': (now - timedelta(days=1)).isoformat()}
        card.due_at = (now + timedelta(days=days)).isoformat()
        db.update_card(card)
    with db.study_transaction() as conn:
        for card, days in zip(cards[3:], [-1, 1]):
            conn.execute('INSERT INTO placement_pending VALUES(?,?,?)',
                (card.card_id, (now + timedelta(days=days)).isoformat(), json.dumps({'book_id': book})))
        assert pp.inventory(db, 'en') == dict(levels=['A1'], books=[dict(id=book, title='Paused')],
            new_count=0, due_count=1, long_count=1, verify_count=1)
        assert not pp.pool(db, 'en', 'screening')
        assert len(pp.pool(db, 'en', 'placement')) == 3
        assert [r['card_id'] for r in pp.pool(db, 'en', 'recheck')] == [cards[2].card_id]
        assert [r['card_id'] for r in pp.pool(db, 'en', 'verify')] == [cards[3].card_id]


def test_legacy_answers_and_reservation_moving_to_another_source(db):
    alternate, original = db.save_book('en', 'Alternate'), db.save_book('en', 'Original')
    entry, card = word(db, original)
    db.set_membership(alternate, 'custom', entry.id, True)
    ctx = db.add_extra_context('custom', entry.id, dict(sentence='Another ___.', target_form='tea'), book_id=alternate)
    with db.study_transaction() as conn:
        conn.execute("UPDATE custom_contexts SET blank_answers_json='[]' WHERE id=?", (ctx.id,))
        conn.execute('INSERT INTO placement_pending VALUES(?,?,?)',
                     (card.card_id, '2020-01-01T00:00:00+00:00', json.dumps({'book_id': original})))
        assert pp.pool(db, 'en', 'verify')[0]['book_id'] == original
    db.delete_book(original)
    with db.study_transaction():
        assert pp.inventory(db, 'en')['verify_count'] == 1
        assert pp.pool(db, 'en', 'verify')[0]['book_id'] == alternate
        assert pp.pick(db, card, alternate)[1].blank_answers == ['tea']
        assert pp.pick(db, card, original) is None
        assert pp.pick(db, card, context_id=entry.contexts[0].id) is None


def test_usage_tiers_holdouts_and_repeated_collection(db):
    book = db.save_book('en', 'Play', enabled=False)
    db.save_book('en', '过筛补漏', study_mode='recognition')
    def example(sentence, usage, tier=0):
        return dict(sentence=sentence, usage_id=usage, target_form='play', blank_answers=['play'],
                    translation_zh='用法测试', inflection_tier=tier)
    entry, card = db.create_custom_entry(dict(lang='en', headword='play', cefr_level='A1', gloss_zh='打球或戏剧',
        extra_fields=dict(gloss_policy='a1_zh', usages=[dict(id='verb', pos='v.', gloss_zh='打球'),
                                                     dict(id='noun', pos='n.', gloss_zh='戏剧')]),
        contexts=[example('We ___ tennis.', 'verb'), example('We ___ football.', 'verb', 1),
                  example('I like the ___.', 'noun', 2)], holdout=example('A new ___ opens.', 'noun')), book_id=book)
    prior = entry.contexts[0].model_dump()
    with db.study_transaction() as conn:
        assert pp.pick(db, card, book, previous=prior)[1].id == prior['id']
        assert not pp.pick(db, card, book, context_id='holdout:fake')
        card.unlocked_tier = 1
        assert pp.pick(db, card, book, previous=prior)[1].sentence == 'We ___ football.'
        card.unlocked_tier = 2
        selected, ctx = pp.pick(db, card, book, previous=prior)
        assert selected.gloss_zh == '戏剧' and ctx.usage_id == 'noun'
        assert pp.pick(db, card, book, context_id=prior['id'])[1].id == prior['id']
        assert pp.pick(db, card, book, context_id='lost') is None
        snapshot = db.get_card(card.card_id)
        db.add_synonym_whitelist(entry.contexts[2].id, 'drama')
        gaps = pp.collect(db, 'en', [card.card_id, card.card_id])
        db.save_book('en', 'Paused gaps', gaps, enabled=False, level='B2')
        assert pp.collect(db, 'en', [card.card_id]) == gaps
        assert db.get_card(card.card_id) == snapshot
        assert not pp.disable_options(db, 'en', ['A1'])
        usable = db.study_entry('custom', entry.id)
        assert len(usable.contexts) == 3 and {x.usage_id for x in usable.contexts} == {'noun', 'verb'}
        assert {x.sentence for x in usable.contexts} == {x.sentence for x in entry.contexts}
        noun = next(x for x in usable.contexts if x.usage_id == 'noun')
        assert db._get_whitelist_map(conn, [noun.id]) == {noun.id: ['drama']}
        assert not {x.id for x in entry.contexts}.intersection(x.id for x in usable.contexts)
        assert conn.execute('SELECT count(*) FROM cards WHERE card_type="concept_recall"').fetchone()[0] == 1
        assert not conn.execute('SELECT 1 FROM study_events').fetchone()


def test_bridge_only_and_invalid_collect_rollback(db):
    book = db.save_book('de', 'Deutsch', enabled=False)
    extra = dict(bridge_lang='en', gloss_en='get', gloss_policy='bridge_only',
                 usages=[dict(id='receive', pos='v.', gloss_en='receive')])
    _, card = db.create_custom_entry(dict(lang='de', headword='bekommen', cefr_level='A2', extra_fields=extra,
        contexts=[dict(sentence='Wir ___ Post.', target_form='bekommen', usage_id='receive',
                       translation_en='We get mail.')]), book_id=book)
    with db.study_transaction():
        assert pp.pool(db, 'de', 'placement')[0]['card_id'] == card.card_id
        entry, ctx = pp.pick(db, card, book)
        assert usages.bridge_only(entry) and usages.bridge_gloss(entry) == 'receive'
    with pytest.raises(ValueError), db.study_transaction():
        pp.collect(db, 'en', [card.card_id])
    with db.study_transaction() as conn:
        assert not conn.execute("SELECT 1 FROM books WHERE title='过筛补漏'").fetchone()
        gaps = pp.collect(db, 'de', [card.card_id])
        assert pp.pick(db, card, gaps)[1].translation_en == ctx.translation_en


def test_seed_and_ungraded_personal_cards(tiny_seeds):
    db = DatabaseManager()
    db.init_all()
    card = db.get_card_by_entry('seed', 'de_fixture_a', 'concept_recall')
    _, other = word(db, 'personal_en', level='')
    with db.study_transaction():
        assert card.card_id in {r['card_id'] for r in pp.pool(db, 'de', 'screening')}
        assert pp.pick(db, card, 'seed_de')[1].sentence != '___'
        assert other.card_id not in {r['card_id'] for r in pp.pool(db, 'en', 'placement')}
        assert pp.pool(db, 'en', 'screening', book_id='personal_en')[0]['card_id'] == other.card_id


def test_placement_multi_book_filter_dedup_and_disable_scope(db):
    a = db.save_book('en', 'Book A')
    b = db.save_book('en', 'Book B')
    c = db.save_book('en', 'Book C')
    _, c1 = word(db, a, 'one', 'A1')
    e2, c2 = word(db, a, 'two', 'A1')
    db.set_membership(b, 'custom', e2.id, True)
    db.add_extra_context('custom', e2.id, dict(sentence='Count to ___.', target_form='two'), book_id=b)
    _, c3 = word(db, b, 'three', 'A1')
    _, c4 = word(db, c, 'four', 'A1')

    with db.study_transaction():
        items = pp.pool(db, 'en', 'placement', book_ids=[a, b])
        assert len(items) == 3
        assert {r['card_id'] for r in items} == {c1.card_id, c2.card_id, c3.card_id}
        assert c4.card_id not in {r['card_id'] for r in items}
        dis_ab = pp.disable_options(db, 'en', ['A1'], book_ids=[a, b])
        assert {r['id'] for r in dis_ab} == {a, b}
        dis_all = pp.disable_options(db, 'en', ['A1'])
        assert {r['id'] for r in dis_all} == {a, b, c}
