"""Formal training: repeat transport, aborts, interrupted learning, profile-local evidence."""
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.core.database import DatabaseManager
from app.core.models import AppSettings
from app.core.session import SessionManager


@pytest.fixture
def study(tmp_path):
    db = DatabaseManager(seeds_dir=tmp_path/'empty')
    app = create_app(db=db, session_token='isolated')
    db.save_settings(AppSettings(stage0_batch_size=1))
    _, card = db.create_custom_entry(dict(lang='en', headword='garden', gloss_zh='花园',
        gloss_l2='a place to grow flowers', contexts=[dict(sentence=s, target_form='garden')
        for s in ('The ___ is green.', 'Meet in the ___.')]))
    sm = app.state.sessions
    sm.complete_stage0(card.card_id)
    with TestClient(app,headers={'X-Engel-Token':'isolated'}) as client:
        yield db, sm, client, card.card_id


def answer(cue, word='garden'):
    return {**{k:cue[k] for k in ('question_id','submission_id','card_id','context_id','mode')},
            'user_answers':[word]}


def test_interrupted_settlement_is_invisible(study,monkeypatch):
    db,sm,_,cid=study
    item=sm.next_item(lang='en')['cue']
    previous=db.get_card(cid)
    def stop(*a, **kw): raise RuntimeError('simulated failure')
    with monkeypatch.context() as p:
        p.setattr(db,'increment_encoded_counters',stop)
        with pytest.raises(RuntimeError): sm.submit_answer(cid,item['context_id'],'cloze',['garden'])
    assert db.get_card(cid)==previous and not db.export_user_backup()['review_logs']
    assert SessionManager(db).submit_answer(**answer(item))['card_snapshot']['reps']==1


def test_repeat_across_restart_and_concurrent_managers(study):
    db,sm,client,cid=study
    cue=client.get('/api/session/next?lang=en').json()['cue']
    data=answer(cue)
    with ThreadPoolExecutor(2) as pool:
        results=list(pool.map(lambda s:s.submit_answer(**data), [sm,SessionManager(db)]))
    assert results[0]==results[1]
    db.init_all()
    assert client.post('/api/session/submit',json=data).json()==results[0]
    assert SessionManager(db).submit_answer(**data)==results[0]
    assert client.post('/api/session/submit',json=answer(cue,'other')).status_code==400
    assert client.post('/api/session/submit',json={**data,'submission_id':'stale'}).status_code==400
    assert db.get_card(cid).reps==len(db.export_user_backup()['recall_evidence'])==1


def test_retry_and_hint_are_not_fresh_after_restart(study):
    db,sm,client,cid=study
    first=sm.next_item(lang='en')['cue']
    typo=answer(first,'gaden')
    retry=sm.submit_answer(**typo)
    assert retry['grade']['free_retry'] and sm.submit_answer(**typo)==retry
    sm=SessionManager(db)
    second=sm.next_item(lang='en')['cue']
    assert second['attempt_number']==2 and second['question_id']==first['question_id']
    assert second['submission_id']!=first['submission_id']
    sm.request_hint(cid,second['context_id'],'cloze',2,question_id=second['question_id'])
    sm=SessionManager(db)
    continued=sm.next_item(lang='en')['cue']
    assert continued['hint_level']==2 and continued['context_id']==first['context_id']
    assert sm.submit_answer(**answer(continued))['queued_retest']
    gap=sm._retest_queue[0].remaining_gap
    sm=SessionManager(db)
    assert sm._retest_queue[0].remaining_gap==gap
    assert sm.get_queue_summary(lang='en')['in_session_retests']==1
    q=sm.next_item(lang='en')['cue']
    assert q['is_retest'] and q['context_id']!=first['context_id']
    result=sm.submit_answer(**answer(q))
    assert result['rating']==2 and 'letters' in result['recall']['aids']
    assert not result['recall']['independent'] and not SessionManager(db)._retest_queue


def test_batch_drain_survives_restart(study):
    db,sm,_,cid=study
    db.save_settings(AppSettings(stage0_batch_size=4))
    for word in ['apple','pear','peach','plum']:
        db.create_custom_entry(dict(lang='en',headword=word,gloss_zh='水果'))
    for i in range(3): sm.complete_stage0(sm.next_item(lang='en')['cue']['card_id'])
    sm.submit_answer(**answer(sm.next_item(lang='en')['cue']))
    item=SessionManager(db).next_item(lang='en')
    assert item['cue']['mode']=='cloze' and item['stage0_quiz_remaining']==3


def test_override_reverses_automatic_unlock_only(tiny_seeds):
    db=DatabaseManager();db.init_all();sm=SessionManager(db)
    cid=db.get_card_by_entry('seed','de_fixture_a','concept_recall').card_id
    def drill(): return db.get_card_by_entry('seed','de_fixture_a','form_drill')
    r=sm.submit_answer(cid,'de_fixture_a_c1','cloze',['der Tisch'])
    sm.override_review_rating(r['log_id'],4)
    assert drill()
    original=drill()
    sm.override_review_rating(r['log_id'],3)
    assert drill()==original
    sm.override_review_rating(r['log_id'],1)
    assert not drill() and db.get_card(cid).reps==1
    sm.override_review_rating(r['log_id'],4)
    sm.set_card_familiarity(drill().card_id,'known_30d')
    with pytest.raises(ValueError,match='关联卡'): sm.override_review_rating(r['log_id'],1)
    assert drill() and db.get_review_log(r['log_id'])['rating']==4


def test_behavior_separates_assistance_retry_and_actual_first_recall(study):
    db,sm,api,cid=study
    def stats(lang='en'):
        return api.get('/api/stats/summary?lang='+lang).raise_for_status().json()['recall']
    first=sm.next_item(lang='en')['cue']
    for aid in ['audio','paste','paste']:
        api.post('/api/session/aid',json=dict(card_id=cid,question_id=first['question_id'],aid=aid)).raise_for_status()
    sm=SessionManager(db)
    response=sm.submit_answer(**answer(first,'gaden'))
    assert response['grade']['free_retry'] and stats()['typos']==1
    corrected=sm.submit_answer(**answer(sm.next_item(lang='en')['cue']))
    sm.override_review_rating(corrected['log_id'],4)
    assert stats()['aids']=={'audio':1,'paste':1} and stats()['assisted']==1
    assert stats()['total']==1 and stats()['independent']==0 and stats('de')['total']==0
    r=sm.submit_answer(cid,first['context_id'],'cloze',['garden'])
    sm.override_review_rating(r['log_id'],1)
    assert stats()['total']==2 and stats()['independent']==1 and stats()['calibration']['count']==1
    assert stats()['calibration']['independent']==1
    assert [e['kind'] for e in db.export_user_backup()['study_events']].count('aid')==2


def test_chinese_restart_without_client_flags_and_old_submit(study):
    db,sm,api,cid=study
    card=db.get_card(cid);card.stage=2;db.update_card(card)
    first=sm.next_item(lang='en')['cue']
    api.post('/api/session/hint',json=dict(card_id=cid,question_id=first['question_id'],chinese=True)).raise_for_status()
    sm=SessionManager(db)
    resumed=sm.next_item(lang='en')['cue']
    assert resumed['assisted_zh']=='花园' and resumed['aids']==['zh']
    result=sm.submit_answer(**answer(resumed),ttfk_ms=300,active_duration_ms=700)
    assert not result['recall']['independent'] and result['card_snapshot']['stage']==1
    assert db.get_review_log(result['log_id'])['ttfk_ms'] is None
    assert api.post('/api/session/submit',json={'card_id':cid,'user_answers':['garden']}).status_code==422
    assert db.get_card(cid).reps==1


def test_pending_queue_rollback_and_suspension(study,monkeypatch):
    db,sm,api,cid=study
    q=sm.next_item(lang='en')['cue']
    def stop(*a,**kw): raise RuntimeError('gap update failed')
    with monkeypatch.context() as p:
        p.setattr(db,'increment_encoded_counters',stop)
        with pytest.raises(RuntimeError): sm.submit_answer(**answer(q),hint_level=2)
    assert not sm._retest_queue and not SessionManager(db)._retest_queue
    assert sm.submit_answer(**answer(q),hint_level=2)['queued_retest']
    sm.set_card_suspended(cid,True)
    assert sm.next_item(lang='en')['status']=='done'
    sm=SessionManager(db);sm.set_card_suspended(cid,False)
    assert sm.next_item(lang='en')['cue']['is_retest']
    assert api.get('/api/stats/summary?lang=en').json()['recall']['total']==1
