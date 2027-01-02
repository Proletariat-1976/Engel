import json
import subprocess
import sys
import wave

from fastapi.testclient import TestClient
import pytest

from app.api.server import create_app
from app.audio.import_cache import import_cache
from app.audio.manager import AudioManager, compute_audio_key
from app.core.models import AppSettings


def fixture_wave(path):
    with wave.open(str(path), 'wb') as out:
        out.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        out.writeframes(bytes(1600))


@pytest.fixture
def audio(tmp_path):
    return AudioManager(
        cache_dir=tmp_path / 'audio cache',
        models_dir=tmp_path / 'models',
        recordings_dir=tmp_path / 'recordings',
        config_path=tmp_path / 'audio.json',
    )


def configure(audio, tmp_path, body, timeout=20):
    cli = tmp_path / 'speech tool.py'
    cli.write_text(body, encoding='utf-8')
    config = {'en': {'command': [sys.executable, str(cli), '{output}', '{lang}'], 'timeout': timeout}}
    audio.config_path.write_text(json.dumps(config), encoding='utf-8')


def test_external_cli_is_on_demand_utf8_and_cached(tmp_path, audio):
    configure(audio, tmp_path, '''import sys, wave
from pathlib import Path
assert len(sys.argv) == 3 and sys.argv[2] == 'en'
Path(__file__).with_suffix('.txt').write_bytes(sys.stdin.buffer.read())
with wave.open(sys.argv[1], 'wb') as out:
    out.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
    out.writeframes(bytes(1600))
''')
    marker = tmp_path / 'speech tool.txt'
    with TestClient(create_app(audio_manager=audio, session_token='abc')) as client:
        assert client.get('/api/audio/status').status_code == 403
        client.headers['X-Engel-Token'] = 'abc'
        status = client.get('/api/audio/status').json()
        assert status['external']['configured'] == ['en'] and str(tmp_path) not in str(status)
        assert client.get('/api/cover').json()['audio_status'] == status
        assert client.get('/api/session/next').status_code == 200
        assert not marker.exists()
        payload = dict(lang='en', text='  café  & <test> | $() " ___', kind='word', command=['ignored'])
        info = client.post('/api/audio/prepare', json=payload).json()
        assert info['source'] == 'external' and not info['cached']
        assert marker.read_bytes() == 'café & <test> | $() "\n'.encode()
        audio.config_path.unlink()
        assert audio.prepare_audio('en', payload['text'], 'word', settings=AppSettings(audio_engine_en='external'))['cached']
        assert client.post('/api/audio/prepare', json=dict(payload, kind='sentence', local_only=True)).status_code == 404
        del client.headers['X-Engel-Token']
        assert client.get(info['url'].split('?')[0]).status_code == 403
        response = client.get(info['url'], headers={'range': 'bytes=0-3'})
        assert response.status_code == 206 and response.content == b'RIFF'


def test_cache_import(tmp_path, audio):
    assert compute_audio_key('en', 'hello', 'word') == compute_audio_key('en', '  hello  ', 'word')
    assert compute_audio_key('de', '   Test  + Akk', 'word') == compute_audio_key('de', 'Test', 'word')
    fixture_wave(tmp_path / 'sound.WAV')
    manifest = tmp_path / 'manifest.json'
    row = dict(lang='en', kind='word', text='hello', file='sound.WAV')
    manifest.write_text(json.dumps([row]), encoding='utf-8')
    assert import_cache(manifest, audio.recordings_dir) == (1, 0)
    assert import_cache(manifest, audio.recordings_dir) == (0, 1)
    assert audio.get_status()['recordings_files'] == 1
    assert audio.prepare_audio('en', 'hello', 'word')['cached']
    for name in ('../sound.wav', str(tmp_path / 'sound.WAV'), 'sound.txt', 'https://example.org/test.wav'):
        manifest.write_text(json.dumps([dict(row, file=name)]), encoding='utf-8')
        with pytest.raises(ValueError):
            import_cache(manifest, audio.recordings_dir)


def test_disabled_and_invalid_config(audio, monkeypatch):
    monkeypatch.setattr(subprocess, 'run', lambda *a, **kw: pytest.fail('unexpected execution'))
    assert audio.get_status()['external']['configured'] == []
    with pytest.raises(FileNotFoundError, match='Kokoro|未配置'):
        audio.prepare_audio('de', 'Test')
    audio.config_path.write_text('{', encoding='utf-8')
    assert audio.get_status()['external']['config_error']
    for spec in ({'command': 'speech {output}'}, {'command': ['relative', '{output}']},
                 {'command': [sys.executable, '{text}', '{output}']}, {'command': [sys.executable]},
                 {'command': [sys.executable, '{output}'], 'timeout': 0}):
        audio.config_path.write_text(json.dumps({'en': spec}), encoding='utf-8')
        assert audio.get_status()['external']['invalid'] == ['en']
        with pytest.raises(ValueError):
            audio.prepare_audio('en', 'test', settings=AppSettings(audio_engine_en='external'))
    for code in ('../en', 'en\\de', '/de', 'con', 'C:'):
        with pytest.raises(ValueError):
            audio.prepare_audio(code, 'test')
    for filename in ('../test.wav', 'x.wav', '0' * 24 + '.json'):
        with pytest.raises((ValueError, FileNotFoundError)):
            audio.resolve_cache_file('en', filename)


@pytest.mark.parametrize('body, message', [
    ('import time; time.sleep(10)', '超时'),
    ('raise SystemExit(3)', '失败'),
    ('pass', '没有生成'),
    ('import sys; open(sys.argv[1], "wb").write(b"garbage")', 'WAV'),
])
def test_failed_command_does_not_publish(tmp_path, audio, body, message):
    configure(audio, tmp_path, body, timeout=1)
    with pytest.raises((ValueError, RuntimeError), match=message):
        audio.prepare_audio('en', 'test')
    assert not list((audio.cache_dir / 'en').iterdir())
