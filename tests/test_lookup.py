import json
import socket

import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app import paths
from app.core import catalog, offline_translation, training


@pytest.fixture
def local(tiny_seeds):
    with TestClient(create_app(session_token='test'), headers={'X-Engel-Token':'test'}) as client:
        def find(text, lang='en', **params):
            return client.get('/api/lookup', params=dict(lang=lang, text=text, **params)).raise_for_status().json()
        yield client.app.state.db, find


def test_local_before_extensions(local, monkeypatch, tmp_path):
    monkeypatch.setattr(paths, 'MODELS_DIR', tmp_path / 'empty')
    db, find = local
    note = dict(word='runner', meaning='跑步者', pos='n.', example='A runner.', translation='跑步者。')
    for word in ('go','run','study','child','give up'):
        db.create_custom_entry(dict(lang='en',headword=word,gloss_zh='本机',pos='v.',ipa='/x/',
                                    extra_fields={'family_notes':[note]} if word=='run' else {}))
    for word in ('das Haus','der Hund','die Katze','spielen','klein'):
        db.create_custom_entry(dict(lang='de',headword=word,gloss_zh='德语'))
    assert find('unknown')=={'source':'none'}
    assert not db.seed_db_path.with_name('extensions.db').exists()
    catalog.extensions(db).install('\n'.join(json.dumps(dict(headword=w, gloss_zh='外词典'))
        for w in ('went','runner','whistle')), 'en','试验','1','CC0')
    for text, word in [('Went','go'),('running','run'),('studied','study'),('children','child'),('gave up','give up')]:
        hit = find(text)
        assert (hit['headword'],hit['source'],hit['gloss_zh'],hit['ipa']) == (word,'card','本机','/x/')
    for text, word in [('Häusern','das Haus'),('den Hunden','der Hund'),('Katzen','die Katze'),('spielst','spielen'),('kleinen','klein')]:
        assert find(text,'de')['headword']==word
    assert find('runner')['family_meaning']=='跑步者'
    assert find('nahm','de')['headword']=='nehmen'
    assert find('whistled')['source']=='dictionary'
    for text in (' ', 'give up on it', 'went, run', 'run!'):
        assert find(text)=={'source':'none'}
    assert find('whistle','de')=={'source':'none'}


def test_protected_lookup_is_read_only(local, monkeypatch):
    calls = []
    def translate(lang, text):
        calls.append(text)
        return '泄题 went' if text=='hint' else '同伴'
    monkeypatch.setattr(offline_translation, 'translate', translate)
    db, find = local
    entry, card = db.create_custom_entry(dict(lang='en', headword='go', gloss_zh='去',
        contexts=[dict(sentence='They ___ with a companion.', target_form='went', blank_answers=['went'])],
        extra_fields={'family_notes':[dict(word='goer',meaning='常客',pos='n.',example='A goer.',translation='常客。')]}))
    db.create_custom_entry(dict(lang='en',headword='companion',gloss_zh='伙伴',
        contexts=[dict(sentence='They went with a ___.',target_form='companion')]))
    catalog.extensions(db).install(json.dumps(dict(headword='went',gloss_zh='去')), 'en','测试','1','CC0')
    turn = training.new_turn(card.card_id, entry.contexts[0].id, 'cloze')
    with db._connect_user(write=True) as conn:
        training.save_turn(conn, turn)
    def snapshot():
        with db._connect_user() as conn:
            return list(conn.iterdump())
    before = snapshot()
    for word in ('go','went','gone','going','went with','goer'):
        assert find(word)=={'source':'none'}
    hit = find('companion',question_id=turn['question_id'],detail=True)
    assert hit['gloss_zh']=='伙伴' and 'went' not in str(hit) and 'sense_uid' not in hit
    assert calls==[]
    assert find('hint')=={'source':'none'}
    assert find('partner')['source']=='translation'
    assert calls==['hint','partner']
    assert snapshot()==before


def test_translation_last_and_cached(local, monkeypatch, tmp_path):
    db, find = local
    monkeypatch.setattr(paths, 'MODELS_DIR', tmp_path)
    for name in (offline_translation.EN_ZH, offline_translation.DE_EN):
        folder = tmp_path / name / 'model'
        folder.mkdir(parents=True)
        (folder / 'model.bin').touch()
    calls = []
    class Fake:
        def encode(self,text,out_type):
            calls.append(text)
            return [text]
        def translate_batch(self,batch,**kwargs):
            from types import SimpleNamespace
            return [SimpleNamespace(hypotheses=[['pharmacy' if batch==[['Apotheke']] else '药店']])]
    monkeypatch.setattr(offline_translation,'_load',lambda folder:(Fake(),Fake()))
    for _ in range(2):
        hit = find('Apotheke','de')
        assert (hit['headword'],hit['via'],hit['gloss_zh'])==('Apotheke','en','药店')
    catalog.extensions(db).install('{"headword":"Apotheke","gloss_zh":"词典"}', 'de','测试','1','CC0')
    assert find('Apotheke','de')['source']=='dictionary'
    db.create_custom_entry(dict(lang='de',headword='die Apotheke',gloss_zh='词卡'))
    assert find('Apotheke','de')['source']=='card'
    assert calls==['Apotheke','pharmacy']


def test_installed_translation_offline(local,monkeypatch):
    if not all((paths.MODELS_DIR / name / 'model/model.bin').exists()
               for name in (offline_translation.EN_ZH,offline_translation.DE_EN)):
        pytest.skip('requires installed Argos models')
    def blocked(*args,**kwargs):
        pytest.fail('network access during offline lookup')
    monkeypatch.setattr(socket.socket,'connect',blocked)
    monkeypatch.setattr(socket,'getaddrinfo',blocked)
    _, find = local
    for lang,word,expected in [('en','sunflower','向日葵'),('en','red apple','苹果'),('de','Krankenhaus','医院')]:
        hit = find(word,lang)
        assert hit['source']=='translation' and expected in hit['gloss_zh']


def test_recognition_flip(local):
    db, find = local
    book = db.save_book('en','认读',study_mode='recognition')
    _, card = db.create_custom_entry(dict(lang='en',headword='child',gloss_zh='孩子'),book_id=book)
    turn = training.new_turn(card.card_id,None,'recognition')
    for flipped in (False,True):
        with db._connect_user(write=True) as conn:
            training.save_turn(conn,dict(turn,flipped=flipped))
        hit = find('children',question_id=turn['question_id'])
        assert hit['source']==('card' if flipped else 'none')


def test_german_hidden_forms_and_distinct_blank(local):
    db, find = local
    entry, card = db.create_custom_entry(dict(lang='de',headword='nehmen',gloss_zh='拿',
        morphology=dict(infinitive='nehmen',pres_3sg='nimmt',praeteritum='nahm',partizip_ii='genommen'),
        contexts=[dict(sentence='Sie ___ den Tisch.',target_form='nimmt',blank_answers=['nimmt'])]))
    with db._connect_user(write=True) as conn:
        training.save_turn(conn,training.new_turn(card.card_id,entry.contexts[0].id,'cloze'))
    for word in ('nehmen','nimmt','nahm','genommen'):
        assert find(word,'de')=={'source':'none'}
    assert find('Tisch','de')['headword']=='der Tisch'


def test_practice_protects_each_blank():
    with TestClient(create_app(session_token='test'), headers={'X-Engel-Token':'test'}) as client:
        db = client.app.state.db
        book = db.save_book('en','练习')
        db.create_custom_entry(dict(lang='en',headword='give up',gloss_zh='放弃',contexts=[dict(
            sentence='We ___ the ghost ___.',target_form='gave up',blank_answers=['gave','up'])]), book_id=book)
        catalog.extensions(db).install('\n'.join(json.dumps(dict(headword=w, gloss_zh='测试'))
            for w in ('gave','up','ghost')), 'en','测试','1','CC0')
        batch = client.post('/api/practice/start', json=dict(lang='en',scope='all',book_id=book,mode='zh')).raise_for_status().json()
        for word in ('give up','up','gave','ghost'):
            result = client.get('/api/lookup',params=dict(lang='en',text=word,round_id=batch['round_id'],index=0)).raise_for_status().json()
            assert result['source']==('dictionary' if word=='ghost' else 'none')
