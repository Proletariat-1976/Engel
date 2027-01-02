"""End-to-end, offline book, scheduling, batch and migration checks."""
import json
from time import perf_counter
from statistics import median

import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.core.database import DatabaseManager
from app.core.session import SessionManager


@pytest.fixture
def client(tiny_seeds):
    with TestClient(create_app(session_token='local-test'), headers={'X-Engel-Token':'local-test'}) as c:
        yield c


def test_reader_progress_senses_and_blind_recall(client):
    db, session = client.app.state.db, client.app.state.sessions
    db.save_book('en','内置基础词','seed_en',False)
    a, b = (db.save_book('en', name) for name in ('读本', '副本'))
    payload = dict(lang='en', headword='bank', pos='n.', gloss_zh='银行', sense_key='financial',
                   morphology={'plural':'banks','collocations':['open a bank account']},
                   confusables={'bench':'长凳'},sense_synonyms={'financial institution':'范围更广'},
                   contexts=[dict(sentence='Visit the ___.',target_form='bank',blank_answers=['bank'])])
    e,card = db.create_custom_entry(payload, book_id=a)
    db.set_membership(b,'custom',e.id,True)
    db.create_custom_entry(dict(payload,gloss_zh='河岸',sense_key='river'),book_id=b)
    db.create_custom_entry(dict(payload,headword='banker',gloss_zh='银行家',contexts=[]),book_id=b)
    lemma = db.get_entry('custom',e.id).lemma_uid
    assert lemma
    related = client.get('/api/entries',params={'lang':'en','lemma_uid':lemma}).raise_for_status().json()
    assert {r['entry']['gloss_zh'] for r in related['items']} == {'银行','河岸'}
    cover = lambda: client.get('/api/cover?lang=en').raise_for_status().json()
    before=cover()
    assert before['scope_count']==3 and before['reading']['studied']==0
    assert [book['title'] for book in before['reading']['books']] == ['读本','副本']
    preview=session.get_stage0_card_preview(card.card_id)['cue']['encode_preview']
    assert preview['plural']=='banks' and preview['confusables']==payload['confusables']
    session.complete_stage0(card.card_id)
    cue=session._build_cue_for_card(db.get_card(card.card_id),db.get_settings())
    assert cue.encode_preview is None and 'open a bank account' not in cue.model_dump_json()
    result=session.submit_answer(card.card_id,cue.context_id,'cloze',['bank'])
    assert result['reveal_info']['collocations']==preview['collocations']==['open a bank account']
    assert cover()['reading']['studied']==1
    session.set_card_suspended(card.card_id,True)
    assert cover()['reading']['studied']==0 and cover()['scope_count']==2
    settings=client.get('/api/settings').json()
    assert settings['theme']=='paper'
    for theme in ('night','serika','gruvbox','paper'):
        client.put('/api/settings',json={**settings,'theme':theme}).raise_for_status()
        assert cover()['settings_summary']['theme']==theme


def test_restore_exact_state_after_restart(client):
    db = client.app.state.db
    s = db.get_settings()
    s.daily_new_limit = 1
    db.save_settings(s)
    session = client.app.state.sessions
    cid = session.next_item(lang='de')['cue']['card_id']
    session.complete_stage0(cid)
    for _ in range(2):
        session.set_card_suspended(cid, True)
    db.init_all()
    session = SessionManager(db)
    session.set_card_suspended(cid, False)
    item = session.next_item(lang='de')
    assert item['cue']['mode']=='cloze' and item['cue']['card_id']==cid
    assert item['queue_summary']['new_available']==0
    _,card = db.create_custom_entry(dict(lang='en',headword='ink',gloss_zh='墨水'),True)
    session.set_card_suspended(card.card_id,True)
    session.set_card_suspended(card.card_id,False)
    assert db.get_card(card.card_id).lifecycle_state=='active'
    s.daily_new_limit = 0
    assert client.put('/api/settings',json=s.model_dump()).json()['daily_new_limit']==0
    assert session.get_queue_summary(lang='en')['new_available']==0
    assert session.next_item(lang='en')['cue']['card_id']==card.card_id


def test_migrate_legacy_progress_and_capture_same_sense(client):
    db = client.app.state.db
    payload = dict(headword='bank',gloss_zh='银行',lang='en',pos='noun',cefr_level='A2')
    entry,card = db.create_custom_entry(payload,True)
    sm = client.app.state.sessions
    sm.submit_answer(card.card_id,entry.contexts[0].id,'cloze',['bank'])
    before = db.export_user_backup()
    # Reproduce a v2 database in the pytest fixture only, including a real FSRS snapshot.
    with db._connect_user(write=True) as conn:
        conn.executescript('''DROP TABLE book_contexts; DROP TABLE book_entries; DROP TABLE books;
            DELETE FROM schema_meta WHERE key='books_initialized';
            UPDATE schema_meta SET value='2' WHERE key='version';
            ALTER TABLE cards DROP COLUMN resume_state;''')
    migrated = DatabaseManager(seed_db_path=db.seed_db_path,user_db_path=db.user_db_path)
    migrated.init_all()
    after = migrated.export_user_backup()
    assert after['cards']==before['cards'] and before['review_logs']==after['review_logs']
    assert migrated.library_page('en',book_id='personal_en')[1]==1
    book = migrated.save_book('en','课外阅读')
    res = client.post('/api/entries',json=dict(payload,book_id=book,cefr_level='B1')).raise_for_status().json()
    assert res['reused'] and res['card']['card_id']==card.card_id
    assert migrated.library_page('en',book_id=book,level='B1')[1]==1
    assert migrated.library_page('en',book_id=book,level='A2')[1]==0
    assert migrated.export_user_backup()['cards']==after['cards']
    other = client.post('/api/entries',json=dict(payload,gloss_zh='河岸',book_id=book)).json()
    assert not other['reused'] and other['card']['card_id']!=card.card_id


def test_scoped_retest_paused_and_resumed(client):
    db = client.app.state.db
    sm = client.app.state.sessions
    eid = 'de_fixture_a'
    card = db.get_card_by_entry('seed',eid,'concept_recall')
    sm.complete_stage0(card.card_id)
    result = sm.submit_answer(card.card_id,'de_fixture_a_c1','cloze',['der Tisch'],hint_level=2)
    assert result['queued_retest']
    db.save_book('de','内置基础词','seed_de',False)
    assert sm.next_item(lang='de')['status']=='done'
    assert sm.get_queue_summary(lang='de')['in_session_retests']==0
    db.save_book('de','内置基础词','seed_de',True)
    assert sm.get_queue_summary(lang='de')['in_session_retests']==1


def test_book_context_and_duplicate_avoidance(client):
    db = client.app.state.db
    book = db.save_book('de','练习')
    eid = 'de_fixture_a'
    data = dict(sentence='Auf dem Foto ist ___ rund.',target_form='der Tisch',book_id=book)
    path = '/api/entries/seed/'+eid+'/contexts'
    assert client.post(path,json=data).status_code==400
    db.set_membership(book,'seed',eid,True)
    cid = client.post(path,json=data).raise_for_status().json()['context']['id']
    assert any(c.id==cid for c in db.study_entry('seed',eid).contexts)
    db.save_book('de','练习',book,False)
    assert not any(c.id==cid for c in db.study_entry('seed',eid).contexts)
    assert db.get_entry('seed',eid).contexts[-1].id==cid


def test_batch_rolls_back_on_write_failure(client,monkeypatch):
    db = client.app.state.db
    create = db._create_book_entry
    def write(conn,target,payload,*args,**kwargs):
        if payload['headword']=='jazz':
            raise ValueError('simulated failure')
        return create(conn,target,payload,*args,**kwargs)
    monkeypatch.setattr(db,'_create_book_entry',write)
    response = client.post('/api/import/commit',json=dict(default_lang='en',raw_text='ink | 墨水\njazz | 爵士乐'))
    assert response.status_code==400 and 'simulated failure' in response.json()['detail']
    assert db.count_entries_by_lang('en')==2 and not db.library_page('en',book_id='personal_en')[1]


def test_same_sense_shared_with_book_specific_examples(client):
    db = client.app.state.db
    def new_book(name):
        return client.post('/api/books',json={'lang':'en','title':name}).json()['id']
    a,b = new_book('阅读'),new_book('课堂')
    raw = 'word,meaning,cefr_level\nink,墨水,A2'
    def commit(text,target):
        return client.post('/api/import/commit', json=dict(book_id=target,default_lang='en',raw_text=text)).raise_for_status().json()
    eid = commit(raw,a)['created_ids'][0]
    card = db.get_card_by_entry('custom',eid,'concept_recall')
    sm = client.app.state.sessions
    sm.complete_stage0(card.card_id)
    ctx = db.get_entry('custom',eid).contexts[0]
    sm.submit_answer(card.card_id,ctx.id,'cloze',['ink'])
    progress = db.get_card(card.card_id)
    added = commit('ink | 墨水 | The ink is blue.',b)
    assert (added['imported_count'],added['linked_count'],added['added_examples'])==(0,1,1)
    assert commit('ink | 墨水 | The ink is blue.',b)['added_examples']==0
    assert db.get_card(card.card_id)==progress
    assert db.study_entry('custom',eid).contexts[0].sentence=='The ___ is blue.'
    assert sm.get_queue_summary(lang='en')['active_total']==1
    db.save_book('en','课堂',b,False)
    assert db.study_entry('custom',eid).contexts[0].sentence=='___'
    assert db.in_scope(card.card_id)
    assert client.put(f'/api/books/{a}/member',json=dict(entry_source='custom',entry_id=eid,include=False)).is_success
    assert not db.in_scope(card.card_id)
    assert client.delete('/api/books/'+b).is_success
    db.init_all()
    assert not db.in_scope(card.card_id)
    assert db.library_page('en',book_id='unfiled')[1]==1
    assert db.get_card(card.card_id)==progress
    assert db.get_latest_review_log_for_card(card.card_id)
    assert client.put(f'/api/books/{a}/member',json=dict(entry_source='custom',entry_id=eid,include=True)).is_success
    assert db.in_scope(card.card_id)
    assert db.library_page('en','INK')[0][0]['book_ids']==[a]
    assert client.delete('/api/books/personal_en').status_code==400
    assert client.put(f'/api/books/{a}/member',json=dict(entry_source='seed',entry_id='de_fixture_a',include=True)).status_code==400
    export = client.get('/api/backup/export').json()
    assert export['books'] and export['book_entries'] and export['schema_version']==7
    assert export['lemmas'] and export['sense_index']
    assert export['settings']['ai_api_key']==''


def test_import_errors_and_progress_isolation(client):
    db = client.app.state.db
    def commit(text,target='personal_en'):
        return client.post('/api/import/commit',json=dict(raw_text=text,default_lang='en',book_id=target))
    data = [dict(headword='rat',gloss_zh='鼠'),dict(headword='cat',gloss_zh='猫',morphology='noun')]
    assert commit(json.dumps(data),'personal_de').status_code==400
    assert db.count_entries_by_lang('en')==2
    res = commit(json.dumps(data)).json()
    assert res['imported_count']==res['error_count']==1
    res = commit('fox | 狐狸 | A fox runs.\nfox | 狐狸 | A fox eats.').json()
    assert res['imported_count']==1 and res['added_examples']==1
    assert len(db.get_entry('custom',res['created_ids'][0]).contexts)==2
    assert db.count_entries_by_lang('en')==4
    assert commit('bear | 熊').json()['imported_count']==1
    assert db.library_page('en','bear')[1]>=2


def test_queue_no_per_word_reads(client,monkeypatch):
    db = client.app.state.db
    reads = []
    get = db.get_entry
    def counted(*args):
        reads.append(args)
        return get(*args)
    monkeypatch.setattr(db,'get_entry',counted)
    def measure(total):
        times = []
        for _ in range(5):
            reads.clear()
            t = perf_counter()
            item = client.get('/api/session/next?lang=en').raise_for_status().json()
            times.append(round(1000*(perf_counter()-t),1))
            assert item['queue_summary']['new_total']==total
            assert len(reads)<=4
        print(f'{total} entries: next median {median(times)} ms ({times}), {len(reads)} entry reads')
    measure(2)
    raw = '\n'.join(f'testword{i} | 测试{i}' for i in range(300))
    t = perf_counter()
    assert client.post('/api/import/commit',json=dict(raw_text=raw,default_lang='en')).json()['imported_count']==300
    print(f'300 imported: {perf_counter()-t:.3f} s')
    measure(302)
    assert client.get('/api/cover?lang=en').json()['total_entries']==302
    assert len(client.get('/api/entries?lang=en').json()['items'])==50


def test_uninstalled_seed_language_stays_out_after_seed_refresh(tmp_path, tiny_seeds):
    db = DatabaseManager()
    db.init_all()
    with db._connect_user(write=True) as conn:
        conn.execute("UPDATE books SET uninstalled=1,enabled=0 WHERE id='seed_en'")
        conn.execute("DELETE FROM book_entries WHERE book_id='seed_en'")
        conn.execute("DELETE FROM cards WHERE lang='en' AND entry_source='seed'")
        conn.execute("DELETE FROM sense_index WHERE entry_source='seed' AND lemma_uid IN "
                     "(SELECT lemma_uid FROM lemmas WHERE lang='en')")
    with db._connect_seed(write=True) as seed:
        seed.execute("DELETE FROM contexts WHERE entry_id IN (SELECT id FROM entries WHERE lang='en')")
        seed.execute("DELETE FROM entries WHERE lang='en'")
        seed.execute("DELETE FROM lexicon_meta WHERE key='seeds_hash'")
    db.init_all()
    db.init_all()
    assert db.count_entries_by_lang('en') == db.library_page('en')[1] == 0
    assert db.count_entries_by_lang('de') == 4
    assert not db.list_dedup_keys_by_lang('en')
    other = DatabaseManager(tmp_path/'other-seed.db', tmp_path/'other-user.db')
    other.init_all()
    assert other.count_entries_by_lang('en') == 2


def test_personal_book_and_entry_revision_are_scoped(client):
    db = client.app.state.db
    book = dict(id='personal_en', lang='en', title='摘录本')
    client.post('/api/books', json=book).raise_for_status()
    assert client.post('/api/books', json=dict(book, id='seed_en', title='新版')).status_code == 400
    data = dict(default_lang='en', book_id=book['id'], raw_text='ink | 墨水 | The ink is blue.')
    eid, = client.post('/api/import/commit', json=data).raise_for_status().json()['created_ids']
    before = db.get_entry('custom', eid)
    ctx = before.contexts[0].id
    path = '/api/entries/personal/' + eid
    payload = dict(fields={'gloss_zh':'墨汁'}, translations={'foreign':'不应保存'})
    assert client.patch(path, json=payload).status_code == 400
    assert db.get_entry('custom', eid).gloss_zh == '墨水'
    payload['translations'] = {ctx:'墨水是蓝色的。'}
    result = client.patch(path, json=payload).raise_for_status().json()
    assert result['gloss_zh'] == '墨汁' and result['contexts'][0]['translation_zh'] == '墨水是蓝色的。'
    assert result['sense_uid'] == before.sense_uid
    db.set_membership(db.save_book('en','共享'), 'custom', eid, True)
    assert client.patch(path, json=payload).status_code == 400
    db.init_all()
    assert any(b['id'] == 'personal_en' and b['title'] == '摘录本' for b in db.book_catalog('en')['books'])


def test_personal_translation_cannot_edit_retired_book_example(client):
    db = client.app.state.db
    book = db.save_book('en', '原书')
    data = dict(default_lang='en', book_id=book, raw_text='ink | 墨水 | The ink is blue.')
    eid, = client.post('/api/import/commit', json=data).raise_for_status().json()['created_ids']
    db.set_membership('personal_en', 'custom', eid, True)
    db.delete_book(book)
    ctx = db.get_entry('custom', eid).contexts[0]
    changes = dict(fields={'gloss_zh': '改动'}, translations={ctx.id: '改动'})
    assert client.patch('/api/entries/personal/' + eid, json=changes).status_code == 400
    assert db.get_entry('custom', eid).gloss_zh == '墨水'


def test_batch_removal_checks_whole_selection_and_keeps_reviews(client):
    db = client.app.state.db
    a, b = [db.save_book('en', title) for title in ('甲', '乙')]
    other = db.save_book('de', '德语')
    data = dict(default_lang='en', book_id=a, raw_text='ink | 墨水 | The ink is blue.')
    eid, = client.post('/api/import/commit', json=data).raise_for_status().json()['created_ids']
    db.set_membership(b, 'custom', eid, True)
    card = db.get_card_by_entry('custom', eid, 'concept_recall')
    client.app.state.sessions.complete_stage0(card.card_id)
    ctx = db.get_entry('custom', eid).contexts[0]
    client.app.state.sessions.submit_answer(card.card_id,ctx.id,'cloze',['ink'])
    progress = db.get_card(card.card_id)
    url = '/api/books/remove'
    for bad in ['missing', 'personal_en', 'seed_de', other]:
        assert client.post(url, json=dict(lang='en', ids=[a, bad])).status_code == 400
        assert db.library_page('en', book_id=a)[1] == 1
    client.post(url, json=dict(lang='en', ids=[a,b])).raise_for_status()
    db.init_all()
    assert not {a,b}.intersection(x['id'] for x in db.book_catalog('en')['books'])
    assert db.get_card(card.card_id) == progress and not db.in_scope(card.card_id)
    assert db.get_latest_review_log_for_card(card.card_id)
    assert db.library_page('en', book_id='unfiled')[1] == 1


def test_reader_settings_round_trip(client):
    url = '/api/settings'
    s = client.get(url).json()
    assert s['typography']['mark'] == 'pen' and s['typography']['bold_mark']
    s['typography'].update(mark='arc', bold_mark=False, weight=600, size=19, head='Georgia')
    s['library_page_size'] = 100
    client.put(url, json=s).raise_for_status()
    assert client.get(url).json() == s
    s['typography']['mark'] = 'unknown'
    assert client.put(url, json=s).status_code == 422
