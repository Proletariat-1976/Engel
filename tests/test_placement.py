"""Use only fixture-owned databases. Exercise the real API and the schedule boundary."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.core import placement_backup, placement_scoring as scoring
from app.core.database import DatabaseManager, local_day_start_utc_iso
from app.core.scheduler import parse_utc, today_local_str
from app.core.training import recent_recall


@pytest.fixture
def client(tmp_path):
    db = DatabaseManager(seeds_dir=tmp_path / 'empty')
    with TestClient(create_app(db, 'local-test'), headers={'X-Engel-Token':'local-test'}) as client:
        yield client


def word(client, name='bank', level='A1', book=None, synonyms=()):
    return client.app.state.db.create_custom_entry(dict(lang='en', headword=name, cefr_level=level,
        gloss_zh='银行', pos='n.', contexts=[dict(sentence=s, target_form=name, blank_answers=[name],
        valid_synonyms=list(synonyms)) for s in ('The ___ is open.', 'Walk to the ___.')]), book_id=book)[1]


def command(client, action, run=None, **kw):
    req = {'lang':'en','action':action, **kw}
    if run:
        req.update(lang=run['lang'],run_id=run['id'],question_id=(run['question'] or {}).get('id',''))
    return client.post('/api/placement',json=req).raise_for_status().json()


def answer(c, run, *answers):
    return command(c,'answer',run,answers=list(answers),give_up=not answers)


def finish(c, run, *answers):
    return command(c,'confirm',answer(c,run,*answers))


@pytest.mark.parametrize('target,counts', [('according to',[2]), ('part-time',[1]), ("don't",[1])])
def test_counts_and_old_paused_question(client,target,counts):
    db = client.app.state.db
    word(client,target)
    run = command(client,'start')
    assert run['question']['counts']==counts and target not in str(run['question'])
    command(client,'pause',run)
    with db.study_transaction() as conn:
        conn.execute("UPDATE placement_runs SET payload=json_remove(payload,'$.question.counts')")
    restored = command(client,'resume',run)
    assert restored['question']['counts']==counts
    checked = answer(client,restored,target)['question']['feedback']
    assert checked['verdict']=='exact' and checked['headword']==target
    assert checked['sentence']==run['question']['sentence'].replace('___',target)


def test_split_cloze_keeps_original_grading_groups(client):
    db=client.app.state.db
    db.create_custom_entry(dict(lang='en',headword='take care of',gloss_zh='照顾',cefr_level='A2',
        contexts=[dict(sentence='I ___ good ___ my cat.',target_form='take ... care of',
                       blank_answers=['take','care of'])]))
    run=command(client,'start')
    assert run['question']['counts']==[1,2]
    checked=answer(client,run,'take','care of')['question']['feedback']
    assert checked['verdict']=='exact' and checked['sentence']=='I take good care of my cat.'


def test_audio_requires_current_blind_prompt_and_survives_retry(client,monkeypatch):
    db=client.app.state.db
    card=word(client,'house',synonyms=['home'])
    run=command(client,'start')
    ref=dict(lang='en',run_id=run['id'],question_id=run['question']['id'])
    path='/api/placement/audio'
    def prepare(lang,text,kind,allow_system_fallback=False,engine_mode=None,settings=None):
        assert (lang,text,kind)==('en','house','word')
        return dict(lang='en',filename='local.wav')
    monkeypatch.setattr(client.app.state.audio,'prepare_audio',prepare)
    for override in (dict(lang='de'),dict(question_id='stale'),dict(run_id='missing')):
        assert client.post(path,json={**ref,**override}).status_code==400
    response=client.post(path,json=ref).raise_for_status()
    assert 'house' not in response.text and response.json()['url'].startswith('/api/audio/stream/en/')
    assert not command(client,'resume',run)['question']['used_audio']  # Prepared, not played.
    command(client,'listened',run)
    command(client,'pause',run)
    assert client.post(path,json=ref).status_code==400
    resumed=command(client,'resume',run)
    retry=answer(client,resumed,'home')
    assert retry['question']['used_audio'] and not retry['question']['feedback']
    checked=answer(client,retry,'house')
    assert checked['question']['feedback']['verdict']=='assisted'
    assert client.post(path,json=ref).status_code==400
    done=command(client,'confirm',checked)
    row=done['report'][0]
    assert row['independent']==0 and row['assisted']==1 and row['score']==.5
    assert db.get_card(card.card_id)==card and not recent_recall(db,'en')['total']


def test_screen_reserve_resume_transfer_undo_and_daily_isolation(client):
    db, sm = client.app.state.db, client.app.state.sessions
    book = db.save_book('en','A1')
    card = word(client,book=book)
    run = command(client,'start',mode='screening',limit=1)
    q = run['question']
    assert 'bank' not in str(q) and card.card_id not in str(run)
    checked = answer(client,run,'bank')
    assert checked['question']['feedback']['verdict'] == 'exact'
    assert db.get_card(card.card_id) == card
    command(client,'pause',checked)
    assert command(client,'resume',run)['question'] == checked['question']
    result = command(client,'confirm',checked)
    assert command(client,'confirm',checked) == result
    assert result['changes']==1 and result['status']=='done'
    assert not list(db.candidates('en','new',today_local_str(),[]))
    assert sm.get_queue_summary(lang='en')['new_total']==0
    assert sm.next_item(lang='en')['status']!='item'
    with pytest.raises(ValueError):
        sm.complete_stage0(card.card_id)
    with db.study_transaction() as conn:
        due = conn.execute('SELECT due_at FROM placement_pending').fetchone()[0]
        assert timedelta(days=6) < parse_utc(due) - datetime.now(timezone.utc) <= timedelta(days=7)
        conn.execute("UPDATE placement_pending SET due_at='2001-01-01T00:00:00+00:00'")
    db.save_book('en','A1',book_id=book,enabled=False)
    assert client.get('/api/placement?lang=en&counts_only=true').json()['verify_count']==1
    check = command(client,'start',mode='verify')
    assert check['question']['sentence'] != q['sentence']
    done = finish(client,check,'bank')
    updated = db.get_card(card.card_id)
    assert updated.lifecycle_state=='active' and updated.stage==1 and updated.unlocked_tier==0
    assert updated.encoded_at is None and not db.in_scope(card.card_id)
    assert db.count_new_encoded_today(local_day_start_utc_iso(),'en')==0
    assert not db.get_latest_review_log_for_card(card.card_id)
    assert recent_recall(db,'en')['total']==0
    assert command(client,'undo',done)['changes']==0
    assert client.get('/api/placement?lang=en').json()['verify_count']==1
    sm.set_card_familiarity(card.card_id,'known_30d')
    assert client.get('/api/placement?lang=en').json()['verify_count']==0
    assert command(client,'undo',result)['skipped']==1
    assert db.get_card(card.card_id).unlocked_tier==2


def test_diagnostic_disputes_no_commit_and_version_guard(client):
    db = client.app.state.db
    cards = [word(client,n) for n in ('bank','river')]
    run = command(client,'start')
    run = command(client,'dispute',answer(client,run,'other'))
    assert run['disputed']==1 and run['count']==0
    run = finish(client,run)
    assert run['count']==1 and run['weak_count']==1 and run['report'][0]['n']==1
    assert [db.get_card(c.card_id) for c in cards]==cards
    for c in cards:
        client.app.state.sessions.set_card_familiarity(c.card_id,'known_30d')
    assert command(client,'apply',run,apply_cards=True)['skipped']==1
    assert all(db.get_card(c.card_id).unlocked_tier==2 for c in cards)
    run = command(client,'start')
    while run['question']:
        run = command(client,'dispute',answer(client,run,'other'))
    assert run['disputed']==2 and run['report'][0]['band']=='未测试'
    assert client.post('/api/placement',json=dict(lang='de',action='resume',run_id=run['id'])).status_code==400


def test_synonym_retry_aid_and_idempotent_application(client):
    db = client.app.state.db
    word(client,'house',synonyms=['home','residence'])
    run = command(client,'start')
    run = answer(client,run,'home')
    assert '词长' not in run['question']['message'] and not run['question']['feedback']
    run = answer(client,run,'home')
    assert '已试过' in run['question']['message']
    run = answer(client,run,'residence')
    assert '词长' in run['question']['message']
    run = finish(client,run,'house')
    assert run['report'][0]['score']==.5 and run['report'][0]['independent']==0
    assert not run['changes'] and not list(db.user_db_path.parent.glob('backups/before-placement-*'))
    result = command(client,'apply',run,apply_cards=True)
    assert result['changes']==1 and command(client,'apply',run,apply_cards=True)==result
    assert len(list(db.user_db_path.parent.glob('backups/before-placement-*')))==1
    assert command(client,'undo',run)['changes']==0
    assert len(list(db.candidates('en','new',today_local_str(),[])))==1


def test_batch_backup_failure_rolls_back_and_same_day_conflict(client,monkeypatch):
    db = client.app.state.db
    card=word(client)
    run = answer(client,command(client,'start',mode='screening'),'bank')
    with monkeypatch.context() as patch:
        def fail(*args):
            raise OSError('disk full')
        patch.setattr(placement_backup,'snapshot',fail)
        response=client.post('/api/placement',json=dict(lang='en',action='confirm',run_id=run['id'],question_id=run['question']['id']))
        assert response.status_code==409
    assert db.get_card(card.card_id)==card and command(client,'resume',run)['count']==0
    client.app.state.sessions.complete_stage0(card.card_id)
    done = command(client,'confirm',run)
    assert done['skipped']==1 and done['changes']==0
    assert db.get_card(card.card_id).lifecycle_state=='encoded_pending_first_test'


def test_german_bridge_holdout_and_form_slip(client):
    db = client.app.state.db
    from app.core import catalog, exchange, holdouts
    def ctx(s):
        return dict(sentence=s,translation_en='the table',blank_answers=['den Tisch'],target_form='den Tisch')
    row=dict(lang='de',headword='Tisch',pos='n.',cefr_level='A1',sense_uid='de:table',
             extra_fields=dict(bridge_lang='en',gloss_en='table',gloss_policy='bridge_only'),
             morphology={'gender':'der'}, contexts=[ctx('Ich sehe ___.')],holdout=ctx('Wir kaufen ___.'))
    meta=dict(title='Test',lang='de',book_uid='table',course_schema=holdouts.COURSE_SCHEMA)
    book=db.save_book('de','Test')
    decoded=exchange.decode_book(exchange.encode_book(meta,[row]))
    eid,=catalog.commit(db,'','de',book,decoded=decoded)['created_ids']
    card=db.get_card_by_entry('custom',eid,'concept_recall')
    client.app.state.sessions.set_card_familiarity(card.card_id,'mastered_90d')
    before=db.get_card(card.card_id)
    run=command(client,'start',lang='de',mode='recheck',cue='target')
    assert run['question']['gloss']=='table' and run['question']['cue_lang']=='en'
    assert 'kaufen' not in str(run)
    done=finish(client,run,'der Tisch')
    assert done['report'][0]['form_rate']==1
    after=db.get_card(card.card_id)
    assert after.fsrs_state['stability']==before.fsrs_state['stability'] and after.stage==before.stage
    assert after.due_at<before.due_at
    assert command(client,'collect',done)['collected']
    db.save_book('de','Test',book_id=book,enabled=False)
    assert db.study_entry('custom',eid).contexts[0].sentence=='Ich sehe ___.'


def test_reset_preview_protects_new_quota_and_scope(client):
    db, sm=client.app.state.db, client.app.state.sessions
    a, b=word(client), word(client,'river','A2')
    sm.complete_stage0(a.card_id)
    sm.set_card_familiarity(b.card_id,'known_30d')
    path='/api/placement/reset'
    payload=dict(lang='en',level='A1')
    preview=client.post(path,json=payload).raise_for_status().json()
    assert preview['count']==1
    assert client.post(path,json=dict(lang='en',level='A2',token=preview['token'])).status_code==400
    token=client.post(path,json=payload).json()['token']
    assert client.post(path,json=dict(payload,token=token)).json()=={'count':1}
    assert db.get_card(a.card_id).lifecycle_state=='new' and db.get_card(b.card_id).lifecycle_state=='active'
    assert db.count_new_encoded_today(local_day_start_utc_iso(),'en')==1
    assert client.post(path,json=dict(payload,token=token)).status_code==400


@pytest.mark.parametrize('n,points,forms,band',[(0,0,0,'未测试'),(3,3,0,'样本不足'),(12,12,0,'表现较高，待加测确认'),
    (18,16,3,'过渡主力级'),(20,17,3,'高熟练级'),(29,24.5,0,'过渡主力级'),(20,8,0,'过渡主力级'),(20,7.5,0,'陌生攻坚级')])
def test_evidence_thresholds(n,points,forms,band):
    assert scoring.report(dict(levels=['A1'],stats={'A1':dict(n=n,points=points,forms=forms)}))[0]['band']==band


def test_adaptive_boundary_and_batch_snapshot(client):
    db = client.app.state.db
    books = {level:db.save_book('en',level) for level in ('A1','A2')}
    for level, book in books.items():
        for i in range(19):
            word(client,f'word{level}{i}',level,book)
    run = command(client,'start',level='A1',limit=30)
    order = []
    while run['question']:
        order.append(run['question']['level'])
        with db._connect_user() as conn:
            private = json.loads(conn.execute('SELECT payload FROM placement_runs WHERE id=?',(run['id'],)).fetchone()[0])
        cid = private['question']['card_id']
        headword = db.get_entry('custom',db.get_card(cid).entry_id).headword
        run = finish(client,run,headword) if order[-1]=='A1' else finish(client,run)
    assert order[:12]==['A1']*6+['A2']*6
    assert run['count']==30 and run['report'][0]['band']=='高熟练级'
    assert run['report'][1]['band']=='陌生攻坚级'
    assert [b['id'] for b in run['disable_books']]==[books['A1']]
    result = command(client,'apply',run,apply_cards=True,book_ids=[books['A1']])
    assert result['changes']==18
    assert len(list(db.user_db_path.parent.glob('backups/before-placement-*')))==1
    assert command(client,'undo',result)['changes']==0
    assert not next(b for b in db.book_catalog('en')['books'] if b['id']==books['A1'])['enabled']


def test_screen_next_batch_prefers_unseen_cards(client):
    db = client.app.state.db
    word(client,'bank')
    word(client,'river')
    for _ in range(2):
        out = finish(client,command(client,'start',mode='screening',limit=1))
        assert out['weak_count']==1
    with db._connect_user() as conn:
        assert conn.execute('SELECT count(DISTINCT card_id) FROM placement_items').fetchone()[0]==2


def test_screen_resume_in_restored_profile(client,tmp_path):
    from app.core import archive
    from app.core.placement import Placement, PlacementRequest
    from app.core.session import SessionManager
    db = client.app.state.db
    word(client,'house')
    word(client,'garden')
    run = command(client,'start',mode='screening',limit=2)
    run = finish(client,run)
    command(client,'pause',run)
    copy = DatabaseManager(tmp_path/'other'/'seed.db',tmp_path/'other'/'study.db',tmp_path/'empty')
    copy.init_all()
    with archive.export(db) as saved:
        archive.restore(copy,saved)
    other=Placement(SessionManager(copy))
    resumed = other.command(PlacementRequest(lang='en',action='resume',run_id=run['id']))
    assert resumed['count']==1 and resumed['question']==run['question']
    assert client.get('/api/placement?lang=en').json()['active'] is None


def test_delete_placement_history_runs(client):
    db = client.app.state.db
    card1 = word(client, 'bank')
    card2 = word(client, 'river')
    card3 = word(client, 'garden')

    # 1. Completed placement run
    done_run = finish(client, command(client, 'start', mode='placement', limit=30))
    done_run = command(client, 'finish', done_run)
    assert done_run['status'] == 'done'

    # 2. Paused incomplete screening run (with 1 confirmed item -> creates placement_pending)
    screen_run = command(client, 'start', mode='screening', limit=2)
    with db._connect_user() as conn:
        q = json.loads(conn.execute('SELECT payload FROM placement_runs WHERE id=?', (screen_run['id'],)).fetchone()[0])['question']
    picked = db.get_entry('custom', db.get_card(q['card_id']).entry_id).headword
    screen_run = finish(client, screen_run, picked)
    screen_run = command(client, 'pause', screen_run)
    with db._connect_user() as conn:
        pending_before = conn.execute('SELECT card_id, due_at, payload FROM placement_pending ORDER BY card_id').fetchall()
        assert len(pending_before) == 1
        assert conn.execute('SELECT count(*) FROM placement_changes WHERE run_id=?', (screen_run['id'],)).fetchone()[0] == 1
        cards_before = {c.card_id: c.model_dump() for c in db.list_cards(langs=['en'])}

    overview = client.get('/api/placement?lang=en').raise_for_status().json()
    ids = {r['id']: r for r in overview['history']}
    assert done_run['id'] in ids and screen_run['id'] in ids
    assert ids[screen_run['id']]['changes'] == 1 and ids[screen_run['id']]['undone'] == 0

    # Delete invalid / cross-language run IDs fails with 400
    assert client.post('/api/placement', json={'lang': 'en', 'action': 'delete', 'run_id': 'missing'}).status_code == 400
    assert client.post('/api/placement', json={'lang': 'de', 'action': 'delete', 'run_id': done_run['id']}).status_code == 400

    # Delete both runs
    assert command(client, 'delete', run_id=done_run['id']) == {'deleted': True, 'id': done_run['id']}
    assert command(client, 'delete', run_id=screen_run['id']) == {'deleted': True, 'id': screen_run['id']}

    overview_after = client.get('/api/placement?lang=en').raise_for_status().json()
    assert overview_after['history'] == []
    assert overview_after['active'] is None

    with db._connect_user() as conn:
        assert conn.execute('SELECT count(*) FROM placement_runs').fetchone()[0] == 0
        assert conn.execute('SELECT count(*) FROM placement_items').fetchone()[0] == 0
        assert conn.execute('SELECT count(*) FROM placement_changes').fetchone()[0] == 0
        pending_after = conn.execute('SELECT card_id, due_at, payload FROM placement_pending ORDER BY card_id').fetchall()
        assert pending_after == pending_before
        cards_after = {c.card_id: c.model_dump() for c in db.list_cards(langs=['en'])}
        assert cards_after == cards_before
    # Ensure card variables are referenced cleanly
    assert {card1.card_id, card2.card_id, card3.card_id} == set(cards_before)


def test_placement_custom_book_ids_flow(client):
    db = client.app.state.db
    a = db.save_book('en', 'Scope A')
    b = db.save_book('en', 'Scope B')
    c = db.save_book('en', 'Scope C')
    expected_ab = set()
    all_cards = []
    for i in range(9):
        hw_a = f'alpha{i}'
        hw_b = f'beta{i}'
        expected_ab.add(hw_a)
        expected_ab.add(hw_b)
        all_cards.append(word(client, hw_a, 'A1', book=a))
        all_cards.append(word(client, hw_b, 'A1', book=b))
    for i in range(2):
        all_cards.append(word(client, f'gamma{i}', 'A1', book=c))
    before_cards = {x.card_id: x.model_dump() for x in db.list_cards(langs=['en'])}

    # Reject invalid / cross-mode book_ids
    assert client.post('/api/placement', json={'lang': 'en', 'action': 'start', 'mode': 'placement', 'book_ids': ['missing']}).status_code == 400
    assert client.post('/api/placement', json={'lang': 'en', 'action': 'start', 'mode': 'screening', 'book_ids': [a]}).status_code == 400

    # Run a placement session scoped strictly to [a, b]
    run = command(client, 'start', mode='placement', limit=30, book_ids=[a, b])
    assert set(run['book_ids']) == {a, b}
    seen_answers = set()
    while run['status'] == 'active' and run['question']:
        with db._connect_user() as conn:
            q_payload = json.loads(conn.execute('SELECT payload FROM placement_runs WHERE id=?', (run['id'],)).fetchone()[0])['question']
        hw = db.get_entry('custom', db.get_card(q_payload['card_id']).entry_id).headword
        seen_answers.add(hw)
        run = finish(client, run, hw)

    assert run['status'] == 'done'
    assert seen_answers == expected_ab
    assert all(not hw.startswith('gamma') for hw in seen_answers)
    assert run['report'][0]['band'] == '高熟练级'
    assert {item['id'] for item in run['disable_books']} == {a, b}
    after_cards = {x.card_id: x.model_dump() for x in db.list_cards(langs=['en'])}
    assert after_cards == before_cards
    assert {x.card_id for x in all_cards} == set(after_cards)
