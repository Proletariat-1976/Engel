"""Real HTTP, SQLite, and scheduling across private throwaway profiles; no audio jobs."""

import base64
import json

import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.core.database import DatabaseManager
from app.core.exchange import decode_book


def _profile(root):
    root.mkdir()
    db = DatabaseManager(seed_db_path=root / 'seed.db', user_db_path=root / 'user.db')
    app = create_app(db=db, session_token='test-catalog')
    return TestClient(app, headers={'X-Engel-Token': 'test-catalog'})


@pytest.fixture
def client(tmp_path):
    with _profile(tmp_path / 'writer') as c:
        yield c


def _book(client, title):
    return client.post('/api/books', json=dict(lang='en', title=title)).raise_for_status().json()['id']


def _library(client, book):
    data = client.get('/api/entries', params=dict(lang='en', book_id=book)).raise_for_status().json()
    assert data['total'] == len(data['items'])
    return data['items']


def _install(client, records, version='1'):
    raw = '\n'.join(json.dumps(row, ensure_ascii=False) for row in records)
    payload = dict(lang='en', name='Polysemy', version=version, license_text='CC0', raw_text=raw)
    result = client.post('/api/dictionaries', json=payload).raise_for_status().json()
    assert result == {'count': len(records), 'skipped': 0}


def _preview(client, payload):
    data = client.post('/api/import/preview', json=payload).raise_for_status().json()
    assert not data['errors'] and data['fingerprint']
    return data


def _commit(client, payload, *, preview=None, selections=None):
    preview = preview or _preview(client, payload)
    body = dict(payload, fingerprint=preview['fingerprint'], selections=selections or {})
    result = client.post('/api/import/commit', json=body).raise_for_status().json()
    assert result['error_count'] == 0, result
    return result


def _review(client, entry_id):
    db = client.app.state.db
    card = db.get_card_by_entry('custom', entry_id, 'concept_recall')
    context = db.study_entry('custom', entry_id).contexts[0]
    client.app.state.sessions.submit_answer(card.card_id, context.id, 'cloze', context.blank_answers)
    assert db.get_latest_review_log_for_card(card.card_id)
    snapshot = db.export_user_backup()
    return snapshot['cards'], snapshot['review_logs']


def _assert_progress(db, previous):
    current = db.export_user_backup()
    assert (current['cards'], current['review_logs']) == previous


def test_extension_recommendations_override_multiple_and_skip(client):
    # Each pair differs on only one ranking dimension. Put the less suitable sense first.
    def sense(word, gloss, domain='音乐', level='B1', rank=100):
        return dict(headword=word, gloss_zh=gloss, domain=domain, cefr_level=level, frequency_rank=rank)

    _install(client, [
        sense('pitch', '球场', domain='体育'), sense('pitch', '音高'),
        sense('rest', '休止符号', level='C2'), sense('rest', '停顿'),
        sense('bar', '小节线', rank=800), sense('bar', '小节'),
    ])
    book = _book(client, '乐理')
    payload = dict(default_lang='en', book_id=book, domain='音乐', level='B1', raw_text='pitch\nrest\nbar\nskipme')
    preview = _preview(client, payload)
    assert not _library(client, book)
    rows = preview['entries']
    for row, gloss in zip(rows[:3], ['音高', '停顿', '小节'], strict=True):
        choices = {option['uid']: option['gloss_zh'] for option in row['_choices']}
        assert row['_bare'] and len(choices) == 2
        assert choices[row['_pick']] == gloss
    assert rows[3]['_pending']
    # Foreign row's uid cannot be used as a choice for a different word.
    invalid = dict(payload, selections={'0': [rows[1]['_pick']]}, fingerprint=preview['fingerprint'])
    assert client.post('/api/import/commit', json=invalid).status_code == 400
    assert not _library(client, book)
    selections = {'0': [c['uid'] for c in rows[0]['_choices']], '3': []}
    result = _commit(client, payload, preview=preview, selections=selections)
    assert result['imported_count'] == 4
    assert {r['entry']['gloss_zh'] for r in _library(client, book)} == {'球场', '音高', '停顿', '小节'}


def test_changed_extension_invalidates_preview_and_uninstall_keeps_review(client):
    book = _book(client, '金融')
    original = dict(id='n1', headword='bank', gloss_zh='银行', pos='n.',
                    contexts=[dict(sentence='The ___ is closed.', target_form='bank', blank_answers=['bank'])])
    _install(client, [original])
    payload = dict(default_lang='en', book_id=book, raw_text='bank')
    old = _preview(client, payload)
    # Stable dictionary source ID: comparing only the choice uid would miss this change.
    _install(client, [dict(original, gloss_zh='银行机构')], version='2')
    stale = dict(payload, fingerprint=old['fingerprint'], selections={'0': [old['entries'][0]['_pick']]})
    assert client.post('/api/import/commit', json=stale).status_code == 400
    assert not _library(client, book)
    fresh = _preview(client, payload)
    assert fresh['fingerprint'] != old['fingerprint']
    _commit(client, payload, preview=fresh)
    row, = _library(client, book)
    entry = row['entry']
    assert entry['gloss_zh'] == '银行机构'
    progress = _review(client, entry['id'])
    removed = client.delete('/api/dictionaries', params={'lang': 'en', 'name': 'Polysemy'}).raise_for_status().json()
    assert removed['removed']
    assert client.get('/api/dictionaries?lang=en').json()['items'] == []
    db = client.app.state.db
    db.init_all()
    saved, = _library(client, book)
    assert saved['entry'] == entry
    _assert_progress(db, progress)


def test_pending_sense_completed_from_prompt_creates_exactly_one_card(client):
    book = _book(client, '自编词表')
    payload = dict(default_lang='en', book_id=book, raw_text='quasar')
    db = client.app.state.db
    before = db.export_user_backup()['cards']
    assert _commit(client, payload)['pending_count'] == 1
    row, = _library(client, book)
    entry = row['entry']
    assert entry['gloss_zh'] == '' and entry['sense_uid']
    assert not row['cards'] and not db.get_card_ids_for_custom_entry(entry['id'])
    assert db.export_user_backup()['cards'] == before
    prompt_url = f'/api/books/{book}/prompt'
    suggestion = client.get(prompt_url).raise_for_status().json()
    assert suggestion['count'] == 1 and entry['sense_uid'] in suggestion['prompt']
    completed = dict(lang='en', headword='quasar', pos='noun', gloss_zh='类星体', sense_uid=entry['sense_uid'],
                     contexts=[dict(sentence='A ___ emits intense light.', target_form='quasar',
                                    blank_answers=['quasar'], translation_zh='类星体发出强光。', inflection_tier=0)])
    for _ in range(2):
        _commit(client, dict(payload, raw_text=json.dumps(completed)))
    updated, = _library(client, book)
    assert updated['entry']['id'] == entry['id']
    assert updated['entry']['sense_uid'] == entry['sense_uid']
    assert updated['entry']['gloss_zh'] == '类星体'
    assert len(updated['cards']) == 1 and updated['cards'][0]['card_type'] == 'concept_recall'
    assert len(db.export_user_backup()['cards']) == len(before) + 1
    assert client.get(prompt_url).raise_for_status().json()['count'] == 0


def test_reader_update_adds_collocations_without_replacing_user_data(client):
    book = _book(client, '精读')
    def update(pairs, plural):
        row = dict(lang='en',headword='bank',gloss_zh='银行',pos='n.',
                   morphology=dict(collocations=pairs,plural=plural))
        return _commit(client, dict(book_id=book,default_lang='en',raw_text=json.dumps(row)))
    update(['open a bank account'], 'banks')
    for _ in range(2):
        assert not update(['a bank loan','open a bank account'], 'other')['imported_count']
    item, = _library(client,book)
    morph = item['entry']['morphology']
    assert morph['plural']=='banks' and morph['collocations']==['open a bank account','a bank loan']


def test_shared_review_example_merge_and_private_vbook_roundtrip(client, tmp_path):
    a, b = _book(client, '阅读'), _book(client, '课堂')
    db = client.app.state.db
    shared = 'They ___ the result.'
    private = 'At a private workshop we ___ the budget.'

    def text(synonym, note, sentence=shared):
        return f'===\n词目: assess\n释义: 评估\n例句: {sentence} | assess\n近义词: {synonym} => {note}\n==='

    source = dict(default_lang='en', book_id=a, raw_text=text('evaluate', '强调价值'))
    _commit(client, source)
    first, = _library(client, a)
    entry = first['entry']
    progress = _review(client, entry['id'])
    _commit(client, dict(source, raw_text=text('judge', '侧重判断')))
    repeated = dict(source, book_id=b, raw_text=text('estimate', '课堂专属辨析', private))
    for _ in range(3):
        assert _commit(client, repeated)['imported_count'] == 0
        _assert_progress(db, progress)
    other, = _library(client, b)
    assert other['entry']['id'] == entry['id'] and set(other['book_ids']) == {a, b}
    contexts = db.get_entry('custom', entry['id']).contexts
    assert len(contexts) == 2 and {c.sentence for c in contexts} == {shared, private}
    example = next(c for c in contexts if c.sentence == shared)
    assert set(example.valid_synonyms) == {'evaluate', 'judge'}
    assert example.synonym_notes == {'evaluate': '强调价值', 'judge': '侧重判断'}
    db.add_synonym_whitelist(example.id, 'personal-answer')

    exported = client.get(f'/api/books/{a}/export?format=vbook').raise_for_status().json()
    meta, senses = decode_book(base64.b64decode(exported['data']))
    assert meta['title'] == '阅读' and meta['book_uid']
    sense, = senses
    assert sense['sense_uid'] == entry['sense_uid']
    assert [c['sentence'] for c in sense['contexts']] == [shared]
    assert '课堂专属辨析' not in json.dumps(senses, ensure_ascii=False)
    assert 'personal-answer' not in sense['contexts'][0]['valid_synonyms']
    with _profile(tmp_path / 'reader') as reader:
        target = _book(reader, '收到的词书')
        incoming = dict(default_lang='en', book_id=target, vbook=exported['data'])
        for _ in range(3):
            _commit(reader, incoming)
        copied, = _library(reader, target)
        assert copied['entry']['sense_uid'] == entry['sense_uid']
        copied_example, = copied['entry']['contexts']
        assert copied_example['sentence'] == shared and copied_example['synonym_notes'] == example.synonym_notes
        assert len(copied['cards']) == 1 and copied['cards'][0]['lifecycle_state'] == 'new'
        assert not reader.app.state.db.export_user_backup()['review_logs']
    _assert_progress(db, progress)


def test_detaching_membership_never_promotes_examples_to_global(client):
    a, b = _book(client, '笔记'), _book(client, '对外分享')
    db = client.app.state.db
    payload = dict(default_lang='en', book_id=a, raw_text='quasar | 类星体 | A quasar shines.')
    eid, = _commit(client, payload)['created_ids']
    progress = _review(client, eid)
    _commit(client, dict(payload, book_id=b, raw_text='quasar | 类星体'))

    def check():
        data = client.get(f'/api/books/{b}/export').raise_for_status().json()['data']
        _, entries = decode_book(base64.b64decode(data))
        assert not entries[0]['contexts']
        _assert_progress(db, progress)

    check()
    db.set_membership(a, 'custom', eid, False)
    assert db.study_entry('custom', eid).contexts[0].sentence == '___'
    check()
    db.set_membership(a, 'custom', eid, True)
    assert db.study_entry('custom', eid).contexts[0].sentence == 'A ___ shines.'
    db.delete_book(a)
    db.init_all()
    check()
    assert db.study_entry('custom', eid).contexts[0].sentence == '___'


def test_capture_completes_pending_and_dictionary_alias_survives_update(client):
    book = _book(client, '手动补全')
    payload = dict(default_lang='en', book_id=book, raw_text='quasar')
    eid, = _commit(client, payload)['created_ids']
    req = dict(lang='en', book_id=book, headword='quasar', gloss_zh='类星体')
    result = client.post('/api/entries', json=req).raise_for_status().json()
    assert result['reused'] and result['entry']['id'] == eid
    progress = _review(client, eid)
    original = dict(id='q', headword='quasar', gloss_zh='类星体', entry_source='seed', ipa='test')
    _install(client, [original])
    preview = _preview(client, payload)
    ext, = [c['uid'] for c in preview['entries'][0]['_choices'] if c['uid'].startswith('ext:')]
    _commit(client, payload, preview=preview, selections={'0': [ext]})
    _install(client, [dict(original, gloss_zh='更新的释义', domain='天文')], '2')
    client.app.state.db.init_all()
    assert len(_preview(client, payload)['entries'][0]['_choices']) == 1
    _commit(client, payload)
    row, = _library(client, book)
    assert row['entry']['gloss_zh'] == '类星体' and row['entry']['domain'] == '天文'
    assert row['entry']['ipa'] == 'test' and len(row['cards']) == 1
    _assert_progress(client.app.state.db, progress)
