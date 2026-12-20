"""Drive the production grading path with a controlled clock and temporary SQLite files."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.core import session, progression
from app.core.models import AppSettings


@pytest.fixture
def study(monkeypatch):
    class Clock(datetime):
        day = 0
        tick = 0

        @classmethod
        def now(cls, tz=None):
            cls.tick += 1
            return (datetime(2026, 1, 1, 6, tzinfo=timezone.utc)
                    + timedelta(days=cls.day, seconds=cls.tick)).astimezone(tz)

    monkeypatch.setattr(session, 'datetime', Clock)
    app = create_app(session_token='offline-test')
    db = app.state.db
    assert db.get_settings().desired_retention == .95
    db.save_settings(AppSettings(bare_cue_probability=1))
    entry, card = db.create_custom_entry(dict(lang='en', headword='garden', gloss_zh='花园',
        gloss_l2='a place to grow flowers', contexts=[
            dict(sentence=s, target_form='garden', blank_answers=['garden'])
            for s in ('The ___ is green.', 'Meet me in the ___.')]))
    with TestClient(app, headers={'X-Engel-Token':'offline-test'}) as client:
        def answer(day, idx=0, **kw):
            Clock.day = day
            payload = dict(card_id=card.card_id, mode='cloze', user_answers=['garden'],
                           ttfk_ms=850, active_duration_ms=2350, context_id=entry.contexts[idx].id)
            # These are deliberately unscheduled observations (even multiple on the
            # same day). Only replace selection; exercise issuance and HTTP grading.
            sm = app.state.sessions
            cue = sm._build_cue_for_card(db.get_card(card.card_id).model_copy(update={'lifecycle_state':'active'}),
                db.get_settings(), forced_context_id=payload['context_id'], forced_mode=kw.get('mode','cloze'),
                is_retest=kw.get('is_retest',False)).model_dump()
            with monkeypatch.context() as p:
                p.setattr(sm,'_select_item',lambda *args: dict(status='item',cue=cue))
                issued = sm.next_item(lang='en')['cue']
            fields = {k:issued[k] for k in ('question_id','submission_id','context_id')}
            return client.post('/api/session/submit', json={**payload, **kw, **fields}).raise_for_status().json()
        yield db, app.state.sessions, client, card.card_id, answer


def test_progression_reopen_distinct_contexts_and_rollback(study):
    db, sm, client, cid, answer = study
    assert answer(0)['rating'] == 3
    assert answer(0)['card_snapshot']['stage'] == 1
    promoted = answer(1)
    assert promoted['card_snapshot']['stage'] == 2 and promoted['rating'] == 3
    assert promoted['card_snapshot']['fsrs_state']['stability'] < 18
    db.init_all()
    cue = session.SessionManager(db)._build_cue_for_card(db.get_card(cid), db.get_settings())
    assert cue.mode == 'cloze' and cue.gloss_l2 and not cue.gloss_zh
    assert answer(2)['rating'] == 3
    assert answer(2, 1)['card_snapshot']['stage'] == 2
    assert answer(3, 0)['card_snapshot']['stage'] == 2
    assert client.get(f'/api/cards/{cid}/forecast').json()['has_example']
    final = answer(4, 1)
    assert final['rating'] == 3 and final['card_snapshot']['stage'] == 3
    assert sm._build_cue_for_card(db.get_card(cid), db.get_settings()).mode == 'bare_cue'
    for rating, stage in [(2,2), (4,3), (1,1), (3,3)]:
        result = sm.override_review_rating(final['log_id'],rating)['card_snapshot']
        assert result['stage'] == stage and result['reps'] == final['card_snapshot']['reps']
        log = db.get_review_log(final['log_id'])
        assert log['stage'] == log['evidence']['after']['stage'] == stage
    assert answer(5,mode='bare_cue')['rating'] == 3
    assert answer(6,mode='bare_cue')['rating'] == 4
    assert answer(7,mode='bare_cue',reveal=True)['card_snapshot']['stage'] == 2
    assert sm._build_cue_for_card(db.get_card(cid), db.get_settings()).mode == 'cloze'


@pytest.mark.parametrize('args,aid', [({'used_audio':True},'audio'), ({'hint_level':1},'text'),
                                     ({'pasted':True},'paste'), ({'attempt_number':2},None)])
def test_assisted_or_retry_never_unlocks(study, args, aid):
    db, sm, _, cid, answer = study
    answer(0)
    result = answer(1, **args)
    assert result['rating'] == (2 if aid else 3)
    assert not result['recall']['independent']
    assert result['recall']['aids'] == ([aid] if aid else [])
    assert sm.override_review_rating(result['log_id'],4)['card_snapshot']['stage'] == 1
    assert db.get_card(cid).lapses == 0


def test_chinese_and_skeleton_survive_until_retest(study):
    db, sm, client, cid, answer = study
    answer(0); answer(1)
    hint = client.post('/api/session/hint',json={'card_id':cid,'chinese':True}).json()
    assert hint == {'gloss_zh':'花园'} and db.get_card(cid).reps == 2
    assert answer(2, used_audio=True, used_chinese=True, hint_level=2)['queued_retest']
    assert db.get_card(cid).reps == 2
    result = answer(2,1,is_retest=True,retest_reason='l2_hint')
    assert result['rating']==2 and result['card_snapshot']['stage']==1
    assert result['recall']['aids']==['audio','letters','zh']
    assert result['card_snapshot']['reps']==3 and not db.get_card(cid).lapses
    assert len(db.export_user_backup()['recall_evidence'])==3
    sm.set_card_familiarity(cid,'reset')
    with pytest.raises(ValueError, match='熟练度'):
        sm.override_review_rating(result['log_id'],3)
    assert answer(3)['card_snapshot']['stage']==1


def test_easy_requires_history_timing_and_independence():
    before = dict(streak=2,day='2026-01-02')
    event = dict(independent=True,day='2026-01-03',stage=3,enabled=True,has_l2=True)
    timing = dict(ttfk=900,duration=2250,idle=False,letters=6)
    assert progression.qualifies_easy(before,event,**timing)
    for bad in [dict(ttfk=None),dict(ttfk=0),dict(ttfk=2500),dict(duration=None),
                dict(duration=300),dict(idle=True),dict(duration=15000)]:
        assert not progression.qualifies_easy(before,event,**{**timing,**bad})
    for bad in [dict(streak=1),dict(just_promoted=True),dict(day=event['day'])]:
        assert not progression.qualifies_easy({**before,**bad},event,**timing)
    assert not progression.qualifies_easy(before,{**event,'independent':False},**timing)


def test_no_transfer_from_duplicate_or_placeholder():
    from app.core.models import ContextItem
    ctx=ContextItem(id='a',entry_id='item',sentence='My ___ is nice.',target_form='garden')
    assert progression.context_key(ctx)==progression.context_key(ctx.model_copy(update={'id':'b','sentence':'MY  ___ is nice.'}))
    assert progression.context_key(ctx.model_copy(update={'sentence':'___'})) is None


def test_preserve_old_settings_and_skip_no_l2(study):
    db,sm,_,cid,answer=study
    answer(0);answer(1)
    db.save_settings(AppSettings(desired_retention=.90,auto_stage2_enabled=False))
    previous=db.get_card(cid)
    db.init_all()
    assert db.get_settings().desired_retention==.90 and db.get_card(cid)==previous
    assert sm._build_cue_for_card(previous,db.get_settings()).gloss_zh=='花园'
    assert answer(2)['card_snapshot']['stage']==1
    db.save_settings(AppSettings())
    entry,card=db.create_custom_entry(dict(lang='de',headword='heute',gloss_zh='今天',contexts=[]))
    for _ in range(2):
        res=sm.submit_answer(card.card_id,None,'cloze',['heute'])
        assert res['card_snapshot']['stage']==1 and not res['recall']['has_l2']
