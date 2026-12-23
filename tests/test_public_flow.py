"""Exercise a fresh installation with a generated, fictional one-card book."""
import base64

from fastapi.testclient import TestClient

from app.api.server import create_app
from app.audio.manager import AudioManager
from app.core import quotes
from app.core.database import DatabaseManager
from app.core.exchange import encode_book


def test_empty_install_import_recall_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(quotes, 'QUOTES_PATH', tmp_path / 'absent.json')
    audio = AudioManager(cache_dir=tmp_path / 'cache', config_path=tmp_path / 'no-config.json')

    def open_app():
        db = DatabaseManager(tmp_path / 'seed.db', tmp_path / 'study.db', tmp_path / 'empty')
        app = create_app(db=db, session_token='fixture', audio_manager=audio)
        return TestClient(app, headers={'X-Engel-Token': 'fixture'})

    word = 'florvex'
    book = encode_book(dict(lang='en', title='Fixture', book_uid='fixture:1'), [dict(
        lang='en', headword=word, pos='n.', sense_uid='fixture:one', gloss_zh='虚构物件',
        contexts=[dict(sentence='Find the ___.', target_form=word, blank_answers=[word],
                       translation_zh='找到那个虚构物件。', inflection_tier=0)])])
    with open_app() as client:
        cover = client.get('/api/cover?lang=en').raise_for_status().json()
        assert cover['all_total_entries'] == 0 and cover['quote']['id'] == 'q_fallback'
        assert client.get('/api/quote/next').json()['quote']['id'] == 'q_fallback'
        assert 'data/audio.json' in client.get('/api/audio/guide').raise_for_status().json()['text']
        assert client.get('/api/session/next?lang=en').json()['status'] == 'done'
        payload = dict(default_lang='en', vbook=base64.b64encode(book).decode('ascii'))
        preview = client.post('/api/import/preview', json=payload).raise_for_status().json()
        result = client.post('/api/import/commit', json=dict(payload, fingerprint=preview['fingerprint'])).raise_for_status().json()
        assert result['imported_count'] == 1 and result['audio_queued'] == 0
        cue = client.get('/api/session/next?lang=en').raise_for_status().json()['cue']
        assert cue['mode'] == 'stage0_encode'
        client.post('/api/session/stage0/complete', json={'card_id': cue['card_id']}).raise_for_status()
        cue = client.get('/api/session/next?lang=en&force_cooldown_bypass=true').raise_for_status().json()['cue']
        missing = client.post('/api/audio/prepare', json={'lang': 'en', 'kind': 'word', 'text': word})
        assert missing.status_code == 404
        fields = {key: cue[key] for key in ('card_id', 'context_id', 'mode', 'question_id', 'submission_id')}
        answer = client.post('/api/session/submit', json=dict(fields, user_answers=[word])).raise_for_status().json()
        assert answer['committed'] and answer['grade']['verdict'] == 'exact'
    with open_app() as client:
        assert client.get('/api/cover?lang=en').json()['all_total_entries'] == 1
        db = client.app.state.db
        assert db.get_card(cue['card_id']).reps == 1
        assert db.get_review_log(answer['log_id'])['verdict'] == 'exact'
