"""Exercise the HTTP contract independently of sense selection and scheduling."""
import base64
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import core
from app.api import catalog as routes
from app.core.exchange import decode_book, encode_book
from app.core.extensions import Extensions


META = dict(title='../阅读:课', lang='en', book_uid='en:book', author='PRIVATE', version='2.0')
ENTRY = dict(lang='en', headword='ink', sense_uid='en:ink', gloss_zh='墨水', pos='n.')


@pytest.fixture
def api(tmp_path, monkeypatch):
    app = FastAPI()
    database = SimpleNamespace(get_settings=Mock(return_value=object()))
    extensions = Extensions(tmp_path / 'dictionary.db')
    catalog = SimpleNamespace(
        preview=Mock(return_value={'fingerprint': 'fp'}),
        commit=Mock(side_effect=lambda *a, **kw: {'imported_count': 1, '_words': ['ink']}),
        export_data=Mock(return_value=(META, [ENTRY])),
        extensions=Mock(return_value=extensions),
    )
    monkeypatch.setattr(core, 'catalog', catalog, raising=False)
    audio = SimpleNamespace(prewarm_words=Mock(return_value=1))
    routes.register_catalog(app, database, audio)
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, db=database, catalog=catalog, audio=audio)


def test_compatible_text_import_and_nonfatal_audio(api):
    payload = dict(default_lang='en', raw_text='ink | 墨水')
    assert api.client.post('/api/import/preview', json=payload).json() == {'fingerprint': 'fp'}
    api.catalog.preview.assert_called_once_with(api.db, **payload, book_id=None, domain='', level='', decoded=None)
    api.audio.prewarm_words.assert_not_called()
    response = api.client.post('/api/import/commit', json=payload).raise_for_status().json()
    # Stage 3: wordbook import never triggers automatic bulk audio prewarm.
    assert response == {'imported_count': 1, 'audio_queued': 0}
    api.audio.prewarm_words.assert_not_called()


def test_export_and_reimport_selection(api):
    data = api.client.get('/api/books/b1/export?format=vbook').raise_for_status().json()
    assert data['filename'].endswith('.vbook') and not set('/\\:') & set(data['filename'])
    assert decode_book(base64.b64decode(data['data'])) == (META, [ENTRY])
    payload = dict(raw_text='', default_lang='en', book_id='b2', domain='写作', level='A2')
    body = dict(payload, vbook=data['data'])
    api.client.post('/api/import/preview', json=body).raise_for_status()
    api.catalog.preview.assert_called_once_with(api.db, **payload, decoded=(META, [ENTRY]))
    choices = dict(fingerprint='fp', selections={'0': ['en:ink']}, skip_duplicates=False, skip_stage0=True)
    api.client.post('/api/import/commit', json={**body, **choices}).raise_for_status()
    api.catalog.commit.assert_called_once_with(api.db, **payload, decoded=(META, [ENTRY]), **choices)
    data = api.client.get('/api/books/b1/export?format=txt').raise_for_status().json()
    assert data['filename'].endswith('.txt') and 'ink | 墨水' in base64.b64decode(data['data']).decode()
    assert api.client.get('/api/books/b1/export?format=html').status_code == 400


@pytest.mark.parametrize('operation', ['preview', 'commit'])
def test_reject_invalid_input_before_catalog(api, operation, monkeypatch):
    url = '/api/import/' + operation
    valid = base64.b64encode(encode_book(META, [ENTRY])).decode()
    for data in (dict(vbook='not@base64'), dict(vbook='eA=='), dict(vbook=valid, raw_text='ink'),
                 dict(vbook=valid, default_lang='de'), dict(default_lang='mixed', raw_text='x')):
        assert api.client.post(url, json=data).status_code == 400
    monkeypatch.setattr(routes, 'MAX_BOOK_BYTES', 4)
    for data in (dict(raw_text='墨水'), dict(vbook=valid)):
        assert api.client.post(url, json=data).status_code == 413
    api.catalog.preview.assert_not_called()
    api.catalog.commit.assert_not_called()
    api.audio.prewarm_words.assert_not_called()


def test_write_failure_does_not_trigger_audio(api):
    for error in (ValueError('预览已失效'), sqlite3.IntegrityError('constraint')):
        api.catalog.commit.side_effect = error
        response = api.client.post('/api/import/commit', json={'raw_text': 'der Tisch | 桌子'})
        assert response.status_code == 400 and '回滚' in response.json()['detail']
    api.audio.prewarm_words.assert_not_called()


def test_completion_contains_only_incomplete_senses_and_no_personal_fields(api):
    complete = dict(ENTRY, sense_uid='already-complete', contexts=[{'sentence': 'I use ___.'}])
    api.catalog.export_data.return_value = (META, [
        dict(ENTRY, extra_fields={'memo': 'PRIVATE'}, fsrs_state='PRIVATE', id='PRIVATE'),
        dict(ENTRY, sense_uid='missing-gloss', gloss_zh='', contexts=[{'sentence': 'I use ___.'}]),
        dict(ENTRY, sense_uid='placeholder', contexts=[{'sentence': '___'}]), complete,
    ])
    response = api.client.get('/api/books/b1/prompt').raise_for_status().json()
    assert response['count'] == 3
    prompt = response['prompt']
    assert all(k in prompt for k in ('JSONL', 'sense_uid', 'en:ink', 'missing-gloss', 'placeholder'))
    assert all(k not in prompt for k in ('PRIVATE', 'already-complete', 'fsrs_state'))
    api.catalog.export_data.return_value = (META, [complete])
    assert api.client.get('/api/books/b1/prompt').json() == {'count': 0, 'prompt': ''}


def test_dictionary_install_update_rollback_remove(api, monkeypatch):
    url = '/api/dictionaries'
    metadata = dict(lang='en', name='Sample', version='1', license_text='CC0')
    csv = 'word,translation\nink,墨水\nmissing,\n'
    assert api.client.post(url, json=dict(metadata, raw_text=csv)).json() == {'count': 1, 'skipped': 1}
    assert api.client.get(url + '?lang=en').json()['items'] == [dict(metadata, count=1)]
    assert api.client.get(url + '?lang=de').json()['items'] == []
    assert api.client.get(url + '?lang=mixed').status_code == 400
    update = dict(metadata, version='2', raw_text=json.dumps(ENTRY))
    invalid = dict(update, raw_text=update['raw_text'] + '\n{')
    assert api.client.post(url, json=invalid).status_code == 400
    assert api.client.get(url + '?lang=en').json()['items'] == [dict(metadata, count=1)]
    assert api.client.post(url, json=update).json() == {'count': 1, 'skipped': 0}
    assert api.client.get(url + '?lang=en').json()['items'] == [dict(metadata, version='2', count=1)]
    monkeypatch.setattr(routes, '_MAX_DICTIONARY_BYTES', 5)
    assert api.client.post(url, json=update).status_code == 413
    assert api.client.delete(url + '?lang=en&name=Sample').json()['removed']
    assert api.client.get(url + '?lang=en').json()['items'] == []
