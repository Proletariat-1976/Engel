"""Practice is deliberately not a second route into the review scheduler."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.core.session import PendingRetest
from app.core.scheduler import FSRSEngine


@pytest.fixture
def client(tiny_seeds):
    with TestClient(create_app(session_token='practice-test'), headers={'X-Engel-Token':'practice-test'}) as c:
        yield c


def start(client, **options):
    request = {'lang':'en', 'scope':'all', **options}
    return client.post('/api/practice/start', json=request).raise_for_status().json()


def action(client, batch, kind, *answers, index=0):
    data = dict(round_id=batch['round_id'], index=index, action=kind, answers=answers)
    return client.post('/api/practice/action', json=data).raise_for_status().json()


def snapshot(client):
    session = client.app.state.sessions
    db = session.db
    with db._connect_user() as conn:
        tables = list(conn.iterdump())
    return tables, deepcopy((session._retest_queue, session._stage0_draining,
                             session._new_introduced_today_counts))


def test_practice_has_no_scheduling_side_effects(client):
    db = client.app.state.db
    book = db.save_book('en', '试读')
    e, card = db.create_custom_entry(dict(lang='en', headword='bank', gloss_zh='银行',
        gloss_l2='a place to keep money', morphology={'collocations':['bank loan']},
        contexts=[dict(sentence='I went to the ___.', target_form='bank', blank_answers=['bank'])]), book_id=book)
    session = client.app.state.sessions
    session._retest_queue.append(PendingRetest(card.card_id,'en',e.contexts[0].id,'l2_hint',3))
    session._stage0_draining['en'] = True
    before = snapshot(client)
    assert not start(client, book_id=book, scope='studied')['questions']
    batch = start(client, book_id=book)
    q, = batch['questions']
    assert q['gloss']=='a place to keep money' and q['parts']==['I went to the ','.']
    assert 'bank' not in str(q) and '银行' not in str(q) and card.card_id not in str(batch)
    assert action(client, batch, 'hint')['skeletons']
    result = action(client, batch, 'answer', 'bank')
    assert result['verdict']=='exact' and result['sentence']=='I went to the bank.'
    assert result['collocations']==['bank loan']
    bare = start(client, book_id=book, mode='bare')
    assert not bare['questions'][0]['parts']
    assert bare['questions'][0]['lengths']==[4] and 'bank' not in str(bare['questions'][0])
    assert 'lengths' not in q
    assert action(client, bare, 'answer', 'other')['verdict']=='miss'
    assert action(client, bare, 'reveal')['expected']==['bank']
    assert start(client, book_id=book, mode='zh')['questions'][0]['gloss']=='银行'
    assert snapshot(client)==before


def test_not_due_or_buried_can_practice_and_missing_l2_is_explicit(client):
    db = client.app.state.db
    session = client.app.state.sessions
    book = db.save_book('en', '主动回忆')
    payload = dict(lang='en', headword='look after', gloss_zh='照顾', gloss_l2='to care for', contexts=[])
    _, card = db.create_custom_entry(payload, book_id=book)
    _, missing = db.create_custom_entry(dict(payload, headword='moon', gloss_zh='月亮', gloss_l2=''), book_id=book)
    session.set_card_familiarity(card.card_id, 'known_30d')
    session.set_card_familiarity(missing.card_id, 'mastered_90d')
    for mode in ['cloze','bare_cue']:
        cue = session._build_cue_for_card(db.get_card(missing.card_id), db.get_settings(), forced_mode=mode)
        assert cue.stage==2 and cue.gloss_zh=='月亮' and not cue.gloss_l2
    before = snapshot(client)
    batch = start(client, book_id=book, scope='studied')
    assert batch['skipped']==1 and batch['available']==1
    assert batch['questions'][0]['counts']==[2]
    assert action(client,batch,'answer','look after')['verdict']=='exact'
    assert snapshot(client)==before
    session.set_card_suspended(card.card_id, True)
    assert not start(client,book_id=book)['questions']
    assert start(client,book_id=book,mode='zh')['available']==1


def test_scope_and_per_book_examples(client):
    db = client.app.state.db
    db.save_book('en','内置基础词','seed_en',False)
    a, b = (db.save_book('en', title) for title in ('课本', '私人笔记'))
    item, _ = db.create_custom_entry(dict(lang='en', headword='take ... away', gloss_zh='拿走',
        cefr_level='A1', gloss_l2='to remove', contexts=[]),book_id=a)
    db.set_membership(b, 'custom', item.id, True)
    for book, obj in [(a,'it'), (b,'my note')]:
        db.add_extra_context('custom',item.id,dict(sentence=f'Please ___ {obj} ___.',
            target_form='take away',blank_answers=['take','away']),book_id=book)
    assert start(client)['available']==1
    db.save_book('en','私人笔记',b,False)
    batch = start(client)
    assert batch['questions'][0]['parts']==['Please ',' it ','.']
    assert action(client,batch,'answer','take','away')['verdict']=='exact'
    assert 'my note' in str(start(client,book_id=b))
    db.save_book('en','课本',a,True,'A2')
    assert not start(client)['available']
    assert not start(client,book_id=a)['questions']
    assert client.post('/api/practice/start',json=dict(lang='de',book_id=a)).status_code==400


def test_bare_length_is_not_a_spelling_or_context_hint():
    from app.core.practice import Question, EntryItem
    for term, lengths in [('half-price',[4,5]), ('MP3 player',[3,6]), ('take ... away',[4,4])]:
        item = EntryItem(id='probe', lang='en', headword=term, gloss_zh='测试', gloss_l2='example')
        prompt = Question(item, None, 'bare').prompt()
        assert prompt['lengths']==lengths and not prompt['parts'] and term not in str(prompt)


def test_irregular_prompt_selects_only_verb_meanings():
    from app.core.practice import Question, EntryItem, PracticeAction
    from app.core.models import AppSettings
    item = EntryItem(id='mixed', lang='en', headword='cost', gloss_zh='费用；花费', gloss_l2='The price',
                     morphology=dict(verb_class='irregular', past='cost', past_participle='cost'),
                     extra_fields={'usages':[dict(id='n',pos='n.',gloss_zh='费用'),
                                             dict(id='v',pos='v.',gloss_zh='花费',gloss_l2='To have a certain price')]})
    question = Question(item, None, 'forms')
    assert question.prompt()['gloss']=='花费'
    result = question.evaluate(PracticeAction(round_id='a', index=0, action='reveal'), AppSettings())
    assert result['form_speech'] == 'cost, cost, cost.'
    assert result['gloss_l2']=='To have a certain price' and result['gloss_bridge']=='花费'
    assert item.gloss_zh=='费用；花费' and item.gloss_l2=='The price'


def test_form_drills_and_retry_do_not_create_or_advance_cards(client):
    db = client.app.state.db
    book = db.save_book('en','变化')
    db.create_custom_entry(dict(lang='en',headword='write',gloss_zh='写',contexts=[],
        morphology=dict(verb_class='irregular',past='wrote',past_participle='written')),book_id=book)
    before = snapshot(client)
    batch = start(client, book_id=book, mode='forms')
    prompt,=batch['questions']
    assert prompt['labels']==['过去式','过去分词']
    assert prompt['form_prompt']=='write' and prompt['gloss']=='写'
    assert 'wrote' not in str(prompt) and 'written' not in str(prompt)
    retry = action(client,batch,'answer','wrote','writen')
    assert retry['retry'] and 'form_speech' not in retry
    result = action(client,batch,'answer','wrote','written')
    assert result['verdict']=='exact' and result['form_speech']=='write, wrote, written.'
    de = start(client, lang='de', mode='forms')
    assert de['questions']
    for idx,q in enumerate(de['questions']):
        result = action(client,de,'reveal',index=idx)
        expected = result['expected']
        assert result['form_speech'] == ', '.join([result['headword'], *expected]) + '.'
        assert len(q['labels'])==len(expected)
        assert action(client,de,'answer',*expected,index=idx)['verdict']=='exact'
    assert snapshot(client)==before


def test_recall_forecast_matches_installed_scheduler(client):
    db = client.app.state.db
    _, card = db.create_custom_entry(dict(lang='en',headword='garden',gloss_zh='花园',contexts=[]))
    url=f'/api/cards/{card.card_id}/forecast'
    assert client.get(url).json()['forecast'] is None
    origin=datetime(2026,1,1,12,tzinfo=timezone.utc)
    engine=FSRSEngine(.90)
    engine.apply_manual_familiarity(card,db.get_settings(),preset='familiar_7d',now=origin)
    initial=card.model_dump()
    prediction=engine.recall_forecast(card,origin+timedelta(hours=23))
    assert prediction['current']==1 and prediction['due_day']==7
    assert prediction['at_due']==pytest.approx(.90)
    smooth = dict(prediction['curve'])
    assert smooth[0] == 1 > smooth[23/24] > smooth[1] > smooth[7]
    assert smooth[7] == prediction['at_due']
    assert all(a[0] < b[0] and a[1] > b[1] for a,b in zip(prediction['curve'], prediction['curve'][1:]))
    for day,p in prediction['points']:
        assert p==engine.get_retrievability(card,origin+timedelta(days=day))
    assert engine.recall_forecast(card,origin+timedelta(days=8))['current']<.90
    assert card.model_dump()==initial
    db.update_card(card)
    before=snapshot(client)
    assert client.get(url).raise_for_status().json()['forecast']['at_due']==pytest.approx(.90)
    assert snapshot(client)==before
    card.lifecycle_state='suspended'
    assert engine.recall_forecast(card) is None


def test_forecast_short_steps_and_long_intervals(client):
    db=client.app.state.db
    _,card=db.create_custom_entry(dict(lang='en',headword='garden',gloss_zh='花园',contexts=[]))
    engine=FSRSEngine(.98)
    now=datetime.now(timezone.utc)
    engine.review(card,1,db.get_settings(),now=now)
    curve=engine.recall_forecast(card,now)
    assert curve['target']==.97 and curve['due_day']==pytest.approx(5/1440)
    assert curve['at_due']==1 and dict(curve['points'])[1]<1
    engine.apply_manual_familiarity(card,db.get_settings(),custom_days=3650,now=now)
    curve=engine.recall_forecast(card,now)
    assert len(curve['points'])<260 and curve['points'][-1][0]>=3650
    assert {1,7,30,3650}<=dict(curve['points']).keys()


def test_round_validation_and_retry(client):
    db = client.app.state.db
    book = db.save_book('en','短练')
    db.create_custom_entry(dict(lang='en',headword='garden',gloss_zh='花园',contexts=[]),book_id=book)
    batch = start(client,book_id=book,mode='zh')
    retry = action(client,batch,'answer','gaden')
    assert retry['retry'] and 'expected' not in retry and 'headword' not in retry
    assert action(client,batch,'answer','garden')['verdict']=='exact'
    for params in [dict(count=0),dict(count=51),dict(mode='essay')]:
        assert client.post('/api/practice/start',json={'lang':'en',**params}).status_code==422
    for index in [-1,1]:
        assert client.post('/api/practice/action',json=dict(round_id=batch['round_id'],index=index,
                                                           action='hint')).status_code in (400,422)


def test_mistake_practice_scopes_and_filters(client):
    import json as _json
    db = client.app.state.db
    book = db.save_book('de', '错题测试册')
    now = datetime.now(timezone.utc)
    d5 = (now - timedelta(days=5)).isoformat()
    d10 = (now - timedelta(days=10)).isoformat()
    d40 = (now - timedelta(days=40)).isoformat()

    def make(headword, gloss, level='A1', *, suspended=False, lapses=0, reps=1):
        entry, card = db.create_custom_entry(dict(
            lang='de', headword=headword, gloss_zh=gloss, gloss_l2=f'meaning of {headword}',
            cefr_level=level, contexts=[dict(sentence='Das ist ___.', target_form=headword, blank_answers=[headword])],
        ), book_id=book)
        card.reps = reps
        card.lapses = lapses
        if suspended:
            card.lifecycle_state = 'suspended'
        db.update_card(card)
        return entry, card

    def add_log(log_id, card_id, reviewed_at, verdict, rating=1, card_type='concept_recall', tags=()):
        with db._connect_user(write=True) as conn:
            conn.execute(
                """INSERT INTO review_logs(id, card_id, reviewed_at, card_type, stage, hint_level,
                   user_input, verdict, rating, error_tags_json)
                   VALUES (?, ?, ?, ?, 1, 0, 'x', ?, ?, ?)""",
                (log_id, card_id, reviewed_at, card_type, verdict, rating, _json.dumps(list(tags))),
            )

    _, c_recent = make('der Apfel', '苹果', lapses=0)
    add_log('l_recent', c_recent.card_id, d10, 'miss', rating=1, tags=['spelling_error'])

    _, c_old = make('das Buch', '书', lapses=0)
    add_log('l_old', c_old.card_id, d40, 'miss', rating=1, tags=['strong_verb_stem_error'])

    e_form, c_form_concept = make('der Tisch', '桌子', lapses=0, reps=0)
    with db._connect_user(write=True) as conn:
        conn.execute(
            """INSERT INTO cards(card_id, entry_source, entry_id, lang, card_type, lifecycle_state,
               stage, unlocked_tier, fsrs_state_json, lapses, reps, created_at, updated_at)
               VALUES ('form_tisch', 'custom', ?, 'de', 'form_drill', 'active', 1, 0, '{}', 0, 1, ?, ?)""",
            (e_form.id, d5, d5),
        )
    add_log('l_form', 'form_tisch', d5, 'form_slip', rating=2, card_type='form_drill', tags=['article_error'])

    _, c_high_lapses = make('das Haus', '房子', lapses=2)

    _, c_two_misses = make('die Zeit', '时间', lapses=0)
    add_log('l_tm1', c_two_misses.card_id, d40, 'miss', rating=1)
    add_log('l_tm2', c_two_misses.card_id, d40, 'form_slip', rating=2, tags=['strong_verb_stem_error'])

    _, c_susp = make('der Stuhl', '椅子', suspended=True, lapses=3)
    add_log('l_susp', c_susp.card_id, d5, 'miss', rating=1, tags=['article_error'])

    make('die Katze', '猫', lapses=0, reps=1)  # studied, never missed

    before = snapshot(client)

    summary = client.get('/api/practice/filters?lang=de').raise_for_status().json()
    assert summary['recent_miss_count'] == 2  # der Apfel + der Tisch (excl. suspended + 40d old)
    assert summary['high_lapse_count'] == 2   # das Haus (lapses=2) + die Zeit (2 misses)
    tag_map = {item['tag']: item['count'] for item in summary['error_tags']}
    assert tag_map == {'article_error': 1, 'spelling_error': 1, 'strong_verb_stem_error': 2}

    assert client.get('/api/practice/filters?lang=invalid').status_code == 400
    assert client.post('/api/practice/start', json=dict(lang='de', scope='error_tag')).status_code == 400
    assert client.post('/api/practice/start', json=dict(lang='de', scope='recent_miss', error_tag='article_error')).status_code == 400

    recent = start(client, lang='de', book_id=book, scope='recent_miss', mode='zh', count=20)
    assert recent['available'] == 2
    assert {q['gloss'] for q in recent['questions']} == {'苹果', '桌子'}

    high = start(client, lang='de', book_id=book, scope='high_lapse', mode='zh', count=20)
    assert high['available'] == 2
    assert {q['gloss'] for q in high['questions']} == {'房子', '时间'}

    by_art = start(client, lang='de', book_id=book, scope='error_tag', error_tag='article_error', mode='zh', count=20)
    assert by_art['available'] == 1
    assert by_art['questions'][0]['gloss'] == '桌子'

    by_stem = start(client, lang='de', book_id=book, scope='error_tag', error_tag='strong_verb_stem_error', mode='zh', count=20)
    assert by_stem['available'] == 2
    assert {q['gloss'] for q in by_stem['questions']} == {'书', '时间'}

    assert snapshot(client) == before
