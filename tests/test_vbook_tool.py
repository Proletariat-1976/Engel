"""Exercise the published authoring instructions with synthetic data only."""
import base64
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.core.database import DatabaseManager
from app.core.exchange import decode_book_full
from tools.vbook_tool import main


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding='utf-8')


def test_guide_to_app_and_back(tmp_path, monkeypatch, capsys):
    guide = Path(__file__).resolve().parents[1] / 'docs' / '批量制作词包指南.md'
    text = guide.read_text(encoding='utf-8')
    meta, first, second = map(json.loads, re.findall(r'```json\n(.*?)\n```', text, re.S))
    monkeypatch.chdir(tmp_path)
    write(Path('demo/book.json'), meta)
    write(Path('demo/batches/002.json'), second)
    write(Path('demo/batches/001.json'), [dict(first[0], _authoring={'note': 'not exported'})])
    commands = re.findall(r'^\.\\\.venv\\Scripts\\python\.exe -m tools\.vbook_tool (.*)$', text, re.M)
    assert len(commands) == 6
    for command in commands:
        assert main(command.split()) == 0
    assert '001.json[0]' in capsys.readouterr().out
    data = Path('output/desk.vbook').read_bytes()
    assert decode_book_full(data) == (meta, first + second, [])
    assert decode_book_full(Path('output/second.vbook').read_bytes()) == decode_book_full(data)
    assert main(['build', 'restored', '--out', 'output/desk.vbook']) == 1
    assert Path('output/desk.vbook').read_bytes() == data
    assert main(['unpack', 'output/desk.vbook', '--out', 'restored']) == 1
    assert main(['unpack', 'output/desk.vbook', '--out', 'bad', '--batch-size', '0']) == 1
    assert not Path('bad').exists()

    db = DatabaseManager(seed_db_path=tmp_path / 'seed.db', user_db_path=tmp_path / 'user.db')
    app = create_app(db=db, session_token='test-authoring')
    with TestClient(app, headers={'X-Engel-Token': 'test-authoring'}) as client:
        book = client.post('/api/books', json={'lang': 'en', 'title': 'Demo'}).raise_for_status().json()
        body = dict(default_lang='en', book_id=book['id'], vbook=base64.b64encode(data).decode())
        preview = client.post('/api/import/preview', json=body).raise_for_status().json()
        assert not preview['errors']
        body.update(fingerprint=preview['fingerprint'], selections={})
        result = client.post('/api/import/commit', json=body).raise_for_status().json()
        assert not result['error_count']
        export = client.get(f"/api/books/{book['id']}/export?format=vbook").raise_for_status().json()
        _, rows, _ = decode_book_full(base64.b64decode(export['data']))
        assert {row['sense_uid'] for row in rows} == {row['sense_uid'] for row in first + second}


def test_recognition(tmp_path):
    meta = dict(title='Demo', lang='de', book_uid='test.de', study_mode='recognition')
    row = dict(lang='de', headword='zulvexblau', sense_uid='z.1', gloss_zh='集星蓝色的（虚构）',
               contexts=[dict(sentence='Die Tür ist zulvexblau.', translation_zh='门是集星蓝色的。')])
    write(tmp_path / 'book.json', meta)
    path = tmp_path / 'batches' / '001.json'
    write(path, [row])
    out = tmp_path / 'demo.vbook'
    assert main(['build', str(tmp_path), '--out', str(out)]) == 0
    assert decode_book_full(out.read_bytes()) == (meta, [row], [])
    row['contexts'][0]['sentence'] = 'Die Tür ist ___.'
    write(path, [row])
    assert main(['lint', str(tmp_path)]) == 1


@pytest.mark.parametrize('change', [
    {}, {'lang': 'de'}, {'extra_fields': {'private_notes': 'skip'}}, {'glos_zh': 'typo'},
    {'contexts': [{'sentence': '___ ___!', 'blank_answers': ['zulvex']}]},
])
def test_rejects_bad_batch_before_writing(tmp_path, change, capsys):
    write(tmp_path / 'book.json', dict(title='Demo', lang='en', book_uid='test.en'))
    row = dict(lang='en', headword='zulvex', sense_uid='s1', gloss_zh='集星盒（虚构）')
    write(tmp_path / 'batches' / '001.json', [row])
    write(tmp_path / 'batches' / '002.json', [dict(row, sense_uid='s2', **change) if change else row])
    out = tmp_path / 'bad.vbook'
    assert main(['build', str(tmp_path), '--out', str(out)]) == 1
    assert '002.json[0]' in capsys.readouterr().err
    assert not out.exists()
