"""Portable usage IDs, private tests and scoped course updates."""
import json

import pytest

from app.api.server import CreateEntryReq, ExtraContextInput
from app.core import catalog, exchange, holdouts, importer
from app.core.database import DatabaseManager


@pytest.fixture
def db(tmp_path):
    db = DatabaseManager(seeds_dir=tmp_path / 'empty')
    db.init_all()
    return db


def example(text, usage):
    return dict(sentence=text, target_form='play', blank_answers=['play'],
                translation_zh='一起玩。', usage_id=usage)


def package():
    meta = dict(title='Group', lang='en', book_uid='group', course_schema=holdouts.COURSE_SCHEMA)
    definitions = [dict(id='sport', pos='v', gloss_zh='打球'), dict(id='music', pos='v', gloss_zh='演奏')]
    entry = dict(lang='en', cefr_level='A1', sense_uid='en-play', headword='play', pos='v',
                 gloss_zh='打球、演奏', gloss_l2='', extra_fields=dict(usages=definitions, gloss_policy='a1_zh'),
                 contexts=[example('We ___ tennis.', 'sport'), example('I ___ the violin.', 'music'),
                           example('They ___ together.', 'sport')], holdout=example('You ___ the piano.', 'music'))
    return meta, [entry]


def test_group_round_trip_including_private_test(db, tmp_path):
    book = db.save_book('en', 'A')
    decoded = exchange.decode_book(exchange.encode_book(*package()))
    assert decoded == package()
    assert 'piano' not in str(catalog.preview(db, '', 'en', book, decoded=decoded))
    eid, = catalog.commit(db, '', 'en', book, decoded=decoded)['created_ids']
    assert not catalog.commit(db, '', 'en', book, decoded=decoded)['updated_count']
    entry = db.get_entry('custom', eid)
    assert entry.extra_fields == decoded[1][0]['extra_fields']
    assert {c.sentence: c.usage_id for c in entry.contexts} == {
        c['sentence']: c['usage_id'] for c in decoded[1][0]['contexts']}
    card = db.get_card_by_entry('custom', eid, 'concept_recall')
    assert holdouts.lookup(db, card, entry).usage_id == 'music'
    assert 'piano' not in str(db.library_page('en'))
    with db._connect_user() as conn:
        for ctx in entry.contexts:
            note = json.loads(conn.execute('SELECT payload FROM context_meta WHERE context_id=?', (ctx.id,)).fetchone()[0])
            assert note['usage_id'] == ctx.usage_id and note['_baseline']
    exported = exchange.decode_book(exchange.encode_book(*catalog.export_data(db, book)))
    other = DatabaseManager(user_db_path=tmp_path / 'other.db', seeds_dir=tmp_path / 'empty')
    other.init_all()
    target = other.save_book('en', 'B')
    catalog.commit(other, '', 'en', target, decoded=exported)
    assert exchange.decode_book(exchange.encode_book(*catalog.export_data(other, target)))[1] == exported[1]


def test_scoped_revision_and_conflicting_definition(db):
    a, b = db.save_book('en', 'A'), db.save_book('en', 'B')
    original, revision = package(), package()
    revision[1][0]['contexts'][-1]['usage_id'] = 'music'
    revision[1][0]['holdout'] = example('You ___ football.', 'sport')
    eid, = catalog.commit(db, '', 'en', a, decoded=original)['created_ids']
    first = db.study_entry('custom', eid).contexts
    assert catalog.commit(db, '', 'en', b, decoded=revision)['linked_count'] == 1
    for book, expected in [(a, original), (b, revision)]:
        row, = catalog.export_data(db, book)[1]
        assert row['holdout'] == expected[1][0]['holdout']
        assert row['contexts'][-1]['usage_id'] == expected[1][0]['contexts'][-1]['usage_id']
    change = catalog.commit(db, '', 'en', a, decoded=revision)
    assert change['retired_examples'] == change['added_examples'] == 1
    assert catalog.commit(db, '', 'en', a, decoded=original)['restored_examples'] == 1
    assert {c['id'] for c in catalog.export_data(db, a)[1][0]['contexts']} == {c.id for c in first}
    revision[1][0]['extra_fields']['usages'][0]['gloss_zh'] = '玩游戏'
    before = catalog.export_data(db, b)
    assert catalog.commit(db, '', 'en', b, decoded=revision)['blocked_count'] == 1
    assert catalog.export_data(db, b) == before


def test_personal_examples_and_json_cannot_silently_rebind(db):
    item = package()[1][0]
    del item['holdout']
    item['extra_fields'].pop('gloss_policy')
    for u in item['extra_fields']['usages']:
        u['gloss_l2'] = 'play ' + u['id']
    raw = json.dumps(item)
    eid, = catalog.commit(db, raw, 'en')['created_ids']
    unchanged = db.get_entry('custom', eid)
    assert unchanged.extra_fields == item['extra_fields']
    assert CreateEntryReq(**item).model_dump()['contexts'][0]['usage_id'] == 'sport'
    extra = ExtraContextInput(**example('We ___ golf.', 'sport')).model_dump()
    for bad in ('', 'unknown'):
        with pytest.raises(ValueError):
            db.add_extra_context('custom', eid, dict(extra, usage_id=bad))
    item['contexts'][-1]['usage_id'] = 'music'
    with pytest.raises(ValueError, match='usage_id'):
        catalog.commit(db, json.dumps(item), 'en')
    assert db.get_entry('custom', eid) == unchanged
    ctx = db.add_extra_context('custom', eid, extra)
    assert ctx.usage_id == 'sport' and ctx in db.get_entry('custom', eid).contexts
    item['contexts'][-1].pop('usage_id')
    assert importer.parse_batch_text(json.dumps(item), 'en')['errors']


@pytest.mark.parametrize('bad', ['training', 'holdout', 'policy', 'duplicate', 'uncovered'])
def test_invalid_groups_rejected_before_storage(db, bad):
    meta, rows = package()
    item, = rows
    if bad == 'training':
        item['contexts'][0]['usage_id'] = 'other'
    elif bad == 'holdout':
        del item['holdout']['usage_id']
    elif bad == 'policy':
        item['gloss_l2'] = 'play'
    elif bad == 'duplicate':
        item['extra_fields']['usages'][0]['id'] = 'music'
    else:
        item['contexts'].pop(1)  # The holdout alone cannot supply coverage.
    with pytest.raises(ValueError):
        exchange.encode_book(meta, rows)
    with pytest.raises(ValueError):
        catalog.commit(db, '', 'en', decoded=(meta, rows))
    with pytest.raises(ValueError):
        db.create_custom_entry(item)
    assert db.library_page('en')[1] == 0
