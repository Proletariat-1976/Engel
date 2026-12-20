"""Recognition transport and storage in an offline disposable profile."""
from base64 import b64decode, b64encode
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.core import exchange
from app.core import training


@pytest.fixture
def client():
    with TestClient(create_app(session_token='local-test'), headers={'X-Engel-Token':'local-test'}) as c:
        yield c


def sense(uid='read:bank', head='bank', contexts=None):
    return dict(lang='en', sense_uid=uid, headword=head, pos='n.', gloss_zh='银行', ipa='/bæŋk/',
                cefr_level='B2', contexts=contexts or [])


def packet(entries, uid='reading:a', title='认读甲'):
    return exchange.encode_book(dict(lang='en', book_uid=uid, title=title, study_mode='recognition'), entries)


def install(c, blob, **extras):
    payload = dict(default_lang='en', vbook=b64encode(blob).decode(), **extras)
    preview = c.post('/api/import/preview', json=payload).raise_for_status().json()
    return c.post('/api/import/commit', json={**payload,'fingerprint':preview['fingerprint']}).raise_for_status().json()


def test_exchange_modes_and_shared_sense(client):
    c = client
    db = c.app.state.db
    ctx = dict(sentence='The bank opens at nine.', translation_zh='银行九点开门。', blank_answers=[])
    blob = packet([sense(contexts=[ctx]), sense('read:ledge','ledge')])
    assert install(c, blob)['imported_count'] == 2
    book, = [b for b in db.book_catalog('en')['books'] if b['study_mode']=='recognition']
    for b in db.book_catalog('en')['books']:
        if b['study_mode'] == 'recall':
            db.save_book('en', b['title'], book_id=b['id'], enabled=False)
    assert c.get('/api/cover?lang=en').raise_for_status().json()['scope_count'] == 2
    data, total = db.library_page(lang='en',book_id=book['id'])
    assert total == 2
    bank = next(r['entry'] for r in data if r['entry']['headword']=='bank')
    eid = bank['id']
    db.set_membership('personal_en','custom',eid,True)
    db.save_book('en', '个人词本', book_id='personal_en', enabled=True)
    assert db.study_entry('custom',eid).contexts[0].sentence == '___'
    assert db.study_entry('custom',eid,'recognition').contexts[0].sentence == ctx['sentence']
    read = db.get_card_by_entry('custom',eid,'recognition')
    recall = db.get_card_by_entry('custom',eid,'concept_recall')
    assert read.card_id != recall.card_id and read.stage == 1 and read.lifecycle_state=='new'
    out = b64decode(c.get(f"/api/books/{book['id']}/export").raise_for_status().json()['data'])
    meta, entries, clusters = exchange.decode_book_full(out)
    assert (meta['study_mode'], meta['book_uid'], clusters) == ('recognition','reading:a',[])
    assert [x['sentence'] for e in entries for x in e['contexts']] == [ctx['sentence']]
    assert install(c,out)['added_examples']==0
    db.delete_book(book['id'])
    assert not db.in_scope(read.card_id) and db.in_scope(recall.card_id)
    assert install(c,blob)['imported_count']==0 and db.in_scope(read.card_id)
    assert db.get_card(read.card_id) == read
    assert not c.post('/api/import/preview',json=dict(default_lang='en',book_id='personal_en',vbook=b64encode(blob).decode())).is_success
    with pytest.raises(ValueError):
        packet([sense(contexts=[dict(ctx,sentence='The ___ opens at nine.')])])


def test_turn_replay_calibration_and_queue_isolation(client):
    c = client
    db, mgr = c.app.state.db, c.app.state.sessions
    ctx = dict(sentence='The bank opens at nine.', translation_zh='银行九点开门。', blank_answers=[])
    install(c,packet([sense(contexts=[ctx]),sense('read:ledge','ledge')]))
    _, writing = db.create_custom_entry(dict(lang='en', headword='ink', gloss_zh='墨水'))
    settings = db.get_settings()
    settings.daily_recognition_new_limit = 1
    db.save_settings(settings)
    read = dict(lang='en', study_filter='recognition')
    next_ = lambda: mgr.next_item(**read)
    result = next_()
    turn = result['cue']
    cid, qid, sid = [turn[k] for k in ('card_id','question_id','submission_id')]
    assert result['queue_summary']['recognition']['new_available']==1 and not turn['flipped']
    with pytest.raises(ValueError):
        mgr.submit_recognition(cid,qid,sid,1)
    action_url = '/api/session/recognition/action'
    action = dict(card_id=cid,question_id=qid)
    assert c.post(action_url,json={**action,'action':'example'}).raise_for_status().json()['example_seen']
    assert c.post(action_url,json={**action,'action':'flip'}).raise_for_status().json()['flipped']
    recall = mgr.next_item(lang='en',study_filter='recall')['cue']
    assert recall['mode']!='recognition' and recall['card_id']==writing.card_id
    continued = type(mgr)(db).next_item(**read)['cue']
    assert continued['question_id']==qid and continued['flipped'] and continued['example_seen']
    out = c.post('/api/session/recognition/submit',json={**action,'submission_id':sid,'rating':1}).raise_for_status().json()
    assert mgr.submit_recognition(cid,qid,sid,1)==out
    with pytest.raises(ValueError):
        mgr.submit_recognition(cid,qid,sid,4)
    first = mgr.next_item(**read)
    assert first['status']=='done' and first['queue_summary']['recognition']['short_steps']==1
    assert first['queue_summary']['recognition']['introduced_today']==1
    assert mgr.override_review_rating(out['log_id'],3)['rating']==3
    mgr.set_card_familiarity(cid,preset='reset')
    rebuilt = next_()['cue']
    assert rebuilt['card_id']==cid and rebuilt['question_id']!=qid
    settings.daily_recognition_new_limit = 0
    db.save_settings(settings)
    assert next_()['cue']['card_id']==cid
    mgr.set_card_suspended(cid,True)
    assert next_()['status']=='done'
    settings.daily_recognition_new_limit = 1
    db.save_settings(settings)
    assert next_()['status']=='done'
    assert mgr.next_item(lang='en',study_filter='recall')['cue']['mode']!='recognition'
    assert db.daily_answers('en',(datetime.now(timezone.utc)-timedelta(days=1)).isoformat())[0]==0


def test_bare_card_resume_across_midnight_with_recall_at_cap(client, monkeypatch):
    db, mgr = client.app.state.db, client.app.state.sessions
    item = sense('read:fiscal','fiscal')
    item['gloss_zh'] = '财政的'
    blob = packet([item])
    book_id = install(client, blob)['book_id']
    row, = db.library_page('en',book_id=book_id)[0]
    eid = row['entry']['id']
    db.set_membership('personal_en','custom',eid,True)
    recall = db.get_card_by_entry('custom',eid,'concept_recall')
    settings = db.get_settings()
    settings.daily_review_mode = 'cap'
    settings.daily_review_limit = 0
    settings.daily_new_limit = 0
    db.save_settings(settings)

    before_midnight = datetime(2026,1,2,23,59,tzinfo=timezone.utc)
    after_midnight = before_midnight + timedelta(minutes=2)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return after_midnight.astimezone(tz)

    monkeypatch.setattr(training,'datetime',Clock)
    monkeypatch.setattr(training,'local_day_start_utc_iso',lambda: '2026-01-03T00:00:00+00:00')
    initial = mgr.next_item(lang='en')['cue']
    ids = [initial[k] for k in ('card_id','question_id','submission_id')]
    assert initial['recognition']['examples']==[]
    mgr.recognition_action(ids[0],ids[1],'flip')
    assert type(mgr)(db).next_item(lang='en')['cue']['flipped']
    rating = mgr.submit_recognition(*ids,3)
    assert mgr.submit_recognition(*ids,3) == rating
    with db._connect_user() as conn:
        assert conn.execute('SELECT reviewed_at FROM review_logs WHERE id=?',(rating['log_id'],)).fetchone()[0] == after_midnight.isoformat()
    assert db.recognition_counts('en','2026-01-03T00:00:00+00:00',after_midnight,30)['introduced_today']==1
    db.delete_book(book_id)
    assert install(client,blob)['book_id']==book_id
    assert db.get_card(ids[0]).model_dump() == rating['card_snapshot']
    assert db.get_card(recall.card_id) == recall
