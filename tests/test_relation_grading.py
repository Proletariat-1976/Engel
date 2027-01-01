"""No external dictionaries or live profiles: same rules in import, study and practice."""
from datetime import datetime, timedelta, timezone

import pytest

from app.core import catalog, exchange, holdouts
from app.core.database import DatabaseManager
from app.core.practice import Practice, PracticeAction, PracticeRequest
from app.core.relations import RelationStore, context_fingerprint, derive
from app.core.session import SessionManager


def ref(term):
    return dict(sense_uid='en:' + term, usage_id='u1')


def group(*terms, kind='near', cid='g', **extra):
    return dict(cluster_id=cid, lang='en', kind='Subgroup', condition='同一用法',
                members=[dict(member_ref=ref(t), headword=t, profile='特点' + str(i))
                         for i,t in enumerate(terms)],
                relations=[{'from':terms[0], 'to':t, 'type':kind} for t in terms[1:]], **extra)


@pytest.fixture
def store(tmp_path):
    return RelationStore(tmp_path/'network.db')


def decide(store, target, candidate, sentence='I see the ___.', **kw):
    return derive(store, member_ref=ref(target), candidate=candidate, target=target,
                  sentence=sentence, lang='en', **kw)


def test_english_exception_is_scoped_to_prompt_direction_and_form(store):
    from app.core.relations import english_slot, project
    prompt = 'They ___ seats before the show.'
    pos = group('swap','exchange',explicit_only=True)
    neg = group('swap','exchange',kind='confusable',cid='currency')
    for g in (pos,neg):
        for i,m in enumerate(g['members']):
            m.update(anchor=str(i),pos='v.')
    neg['members'][1]['member_ref']['usage_id']='money'
    fp = english_slot(pos['members'][0],prompt,'swap')
    pos['relations'][0]['condition_rules']={'only_slots':[fp]}
    neg['relations'][0]['condition_rules']={'skip_slots':[fp]}
    store.import_book('a','1',[neg])
    assert decide(store,'swap','exchange',prompt).verdict=='unknown'
    store.import_book('b','1',[pos])
    assert decide(store,'swap','exchange',prompt).verdict=='valid_synonym'
    assert decide(store,'swap','exchanged',prompt).verdict=='miss'
    assert decide(store,'swap','exchange',prompt.replace('seats','money')).relation=='confusable'
    assert decide(store,'swap','exchange',None).relation=='confusable'
    assert decide(store,'exchange','swap',prompt).verdict!='valid_synonym'
    assert project(neg,*neg['members'],prompt,'swap')[1].verdict=='unknown'
    store.put_lock('fingerprint','exchange','deny')
    assert decide(store,'swap','exchange',prompt,fingerprint='fingerprint').relation=='deny'


def test_english_past_form_and_explicit_bare_exception(store):
    from app.core.relations import english_slot, project
    g=group('bid','offer',explicit_only=True)
    for i,m in enumerate(g['members']):
        m.update(anchor=str(i),pos='v.')
    prompt='My uncle ___ two hundred dollars.'
    fp=english_slot(g['members'][0],prompt,'bid')
    g['relations'][0]['condition_rules']={'only_slots':[fp],'slot_forms':{fp:['offered']},'skip_bare_for':['0']}
    store.import_book('a','1',[g])
    assert project(g,*g['members'],prompt,'bid')[0]=='offered'
    assert decide(store,'bid','offered',prompt).verdict=='valid_synonym'
    assert decide(store,'bid','offer',prompt).verdict=='miss'
    assert decide(store,'bid','offer',None).verdict=='unknown'
    assert decide(store,'offer','bid',None).verdict=='valid_synonym'


def test_reviewed_particle_before_a_preposition_still_checks_tense(store):
    from app.core.relations import english_slot
    g=group('proceed','go on',explicit_only=True)
    for i,m in enumerate(g['members']):
        m.update(anchor=str(i),pos='v.')
    prompt='We will ___ with the meeting.'
    fp=english_slot(g['members'][0],prompt,'proceed')
    g['relations'][0]['condition_rules']={'only_slots':[fp]}
    store.import_book('a','1',[g])
    assert decide(store,'proceed','go on',prompt).verdict=='valid_synonym'
    assert decide(store,'proceed','went on',prompt).verdict=='miss'
    assert decide(store,'proceed','go on','We will ___ with the exam.').verdict=='miss'


@pytest.mark.parametrize('rules',[{'only_slots':['text']},{'skip_slots':[]},{'skip_bare_for':['absent']},
                                  {'slot_forms':{}},{'only_slots':[],'slot_forms':{'x':['anything']}}])
def test_bad_english_slot_rules_are_rejected(store,rules):
    g=group('story','tale')
    g['relations'][0]['condition_rules']=rules
    with pytest.raises(ValueError):
        store.import_book('a','1',[g])


def test_english_explicit_revision_does_not_reintroduce_obsolete_edges(store):
    first=group('make','create','do',version=1)
    first['relations']=[dict(type='near')]
    current=group('make','create','produce',version=2,explicit_only=True)
    store.import_book('a','2',[current])
    store.import_book('b','1',[first])
    assert decide(store,'make','do').verdict=='unknown'
    assert decide(store,'create','produce').verdict=='unknown'
    shown=store.visible_groups(ref('create'),'en',{'en:'+s for s in ['make','do','create','produce']})
    assert {m['headword'] for m in shown[0]['members']}=={'make','create'}


@pytest.mark.parametrize('kind', ['near', 'equiv', 'confusable'])
@pytest.mark.parametrize('sentence', ['I see the ___.', None])
def test_both_directions_and_modes(store,kind,sentence):
    store.import_book('a','1',[group('fall','autumn',kind=kind)])
    for left,right in [('fall','autumn'),('autumn','fall')]:
        result = decide(store,left,right,sentence)
        assert result.relation == kind
        assert result.verdict == ('miss' if kind=='confusable' else 'valid_synonym')


def test_narrower_has_direction_and_requires_positive_context(store):
    store.import_book('a','1',[group('crib','bed',kind='narrower_of')])
    for sentence in [None,'I bought a ___.']:
        wide = decide(store,'crib','bed',sentence)
        assert wide.verdict=='miss' and '宽' in wide.reason
        assert decide(store,'bed','crib',sentence).verdict!='valid_synonym'
    store.set_legacy_state('slot','crib','confirmed_allow')
    assert decide(store,'bed','crib',fingerprint='slot').verdict=='valid_synonym'
    assert decide(store,'bed','crib',None,fingerprint='slot').verdict=='miss'
    store.set_legacy_state('slot','bed','confirmed_allow')
    assert decide(store,'crib','bed',fingerprint='slot').verdict=='miss'


def test_only_whole_candidates_not_target_or_shared_tokens(store):
    store.import_book('a','1',[group('give up','quit')])
    for answer in ('give in','up','quit smoking','give up','gave up','quit now'):
        assert decide(store,'give up',answer).verdict!='valid_synonym'
    assert decide(store,'give up','quit',None).verdict=='valid_synonym'
    assert decide(store,'give up','quits',None).verdict!='valid_synonym'


def test_anchors_inflections_and_edges_do_not_leak(store):
    g = group('affect','effect','change')
    for m,anchor in zip(g['members'],['a','b','c']):
        m['anchor'] = anchor
    g['relations'] = [{'from':'a','to':'b','type':'confusable'},
                      {'from':'a','to':'c','type':'near'}]
    store.import_book('a','1',[g])
    hit = derive(store, member_ref=ref('affect'), target='affected', candidate='effected',
                 sentence='It ___ me.',lang='en')
    assert hit.verdict=='miss' and hit.relation=='confusable'
    assert decide(store,'effect','change').verdict!='valid_synonym'
    assert decide(store,'affect','change').verdict=='valid_synonym'


@pytest.mark.parametrize('flag', ['allow_bare','context_required'])
@pytest.mark.parametrize('at_edge', [True,False])
def test_bare_restrictions_are_scoped(store,flag,at_edge):
    g = group('test','exam')
    (g['relations'][0] if at_edge else g)[flag] = flag=='context_required'
    store.import_book('a','1',[g])
    assert decide(store,'test','exam').verdict=='valid_synonym'
    assert decide(store,'test','exam',None).verdict=='valid_synonym'


@pytest.mark.parametrize('at_edge', [True, False])
@pytest.mark.parametrize('first', [True, False])
def test_explicit_equivalence_overrides_near_only_for_same_usage(store, at_edge, first):
    eq = group('trash','garbage',kind='equiv',cid='a' if first else 'z')
    near = group('trash','garbage','waste',cid='m',allow_bare=False)
    (eq['relations'][0] if at_edge else eq)['allow_bare'] = True
    store.import_book('b','1',[near,eq])
    for t,c in [('trash','garbage'),('garbage','trash')]:
        hit = decide(store,t,c,None)
        assert (hit.verdict,hit.relation) == ('valid_synonym','equiv')
    assert decide(store,'trash','waste',None).verdict == 'valid_synonym'
    near['members'][1]['member_ref']['usage_id'] = 'u2'
    store.import_book('b','2',[near,eq])
    assert (decide(store,'trash','garbage',None).verdict,
            decide(store,'trash','garbage',None).relation) == ('valid_synonym','equiv')


@pytest.mark.parametrize('kind', ['confusable','narrower_of'])
def test_strict_edge_still_beats_bare_equivalence(store,kind):
    store.import_book('b','1',[group('purse','bag',kind='equiv',allow_bare=True),
                               group('purse','bag',kind=kind,cid='strict'),
                               group('purse','bag',kind='near',allow_bare=False,cid='a')])
    for t,c in [('purse','bag'),('bag','purse')]:
        hit = decide(store,t,c,None)
        assert (hit.verdict,hit.relation) == ('miss',kind)


def test_unranked_external_grades_but_never_appears_in_comparisons(store):
    g = group('trash','garbage','rubbish',kind='equiv',allow_bare=True,title='rubbish')
    g['members'][-1].update(cefr_level='',member_ref=dict(lang='en',headword='rubbish',pos='noun',external_gloss='垃圾'))
    g['members'][0]['profile'] = 'rubbish'
    store.import_book('b','1',[g])
    visible = store.visible_groups(ref('trash'),'en',{'en:trash','en:garbage',None})
    assert len(visible[0]['members']) == 2 and 'rubbish' not in str(visible)
    assert decide(store,'trash','rubbish',None).verdict == 'valid_synonym'
    assert decide(store,'trash','rubbish').verdict == 'valid_synonym'


def test_lock_history_priority_and_staleness_without_groups(store):
    def grade():
        return decide(store,'test',' EXAM! ',fingerprint='slot')
    store.set_legacy_state('slot','exam','confirmed_deny')
    assert grade().verdict=='miss'
    store.put_lock('slot','exam','pin_note','特例说明')
    assert grade().verdict=='miss'
    store.put_lock('slot','Exam','allow')
    assert grade().verdict=='valid_synonym' and grade().note=='特例说明'
    store.put_lock('slot','exam','deny')
    store.set_legacy_state('slot','exam','confirmed_allow')
    assert grade().verdict=='miss'
    store.mark_context_changed('slot')
    assert grade().verdict=='valid_synonym' and not grade().note
    store.set_legacy_state('slot','exam','unknown')
    assert grade().verdict=='unknown'


def test_history_cannot_bypass_forms_or_confusables_but_lock_can(store):
    g = group('airplane','plane')
    g['members'][1]['ipa'] = 'pleɪn'
    store.import_book('a','1',[g,group('affect','effect',cid='x',kind='confusable')])
    for target,candidate,sentence in [('airplane','plane','An ___ flew.'),('affect','effect','They ___ us.')]:
        store.set_legacy_state('s',candidate,'confirmed_allow')
        assert decide(store,target,candidate,sentence,fingerprint='s').verdict=='miss'
        store.put_lock('s',candidate,'allow')
        assert decide(store,target,candidate,sentence,fingerprint='s').verdict=='valid_synonym'


def test_near_unbound_union_and_explicit_subgroup_selection(store):
    a = group('start','begin','launch',cid='a')
    b = group('start','begin','commence',cid='b')
    store.import_book('z','1',[b,a])
    assert decide(store,'start','launch').verdict=='valid_synonym'
    assert decide(store,'start','commence').verdict=='valid_synonym'
    assert decide(store,'start','begin').verdict=='valid_synonym'
    assert decide(store,'start','launch',subgroup_id='a').verdict=='valid_synonym'
    assert decide(store,'start','commence',subgroup_id='a').verdict!='valid_synonym'
    assert decide(store,'start','begin',subgroup_id='a').verdict=='valid_synonym'
    assert decide(store,'start','commence',subgroup_id='b').verdict=='valid_synonym'
    assert decide(store,'start','launch',subgroup_id='b').verdict!='valid_synonym'
    assert decide(store,'start','begin',subgroup_id='b').verdict=='valid_synonym'
    assert decide(store,'start','begin',subgroup_id='missing').verdict!='valid_synonym'
    store.set_legacy_state('s','launch','confirmed_allow')
    assert decide(store,'start','launch',fingerprint='s').verdict=='valid_synonym'


def test_pairwise_and_cross_book_multi_near_subgroups(store):
    g1 = group('stack','heap',cid='stack-heap')
    g1['members'][0]['pos'] = g1['members'][1]['pos'] = 'noun'
    g1['members'][0]['profile'] = '常指叠成一摞的书信等'
    g1['members'][1]['profile'] = '口语里常用来表示数量多'
    g2 = group('stack','pile',cid='stack-pile')
    g2['members'][0]['pos'] = g2['members'][1]['pos'] = 'noun'
    g2['members'][0]['profile'] = '常指叠成一摞的书信等'
    g2['members'][1]['profile'] = '指堆在一起的东西'
    store.import_book('b2','1',[g1])
    store.import_book('a2','1',[g2])

    sent = 'She wrote down ___ of useful notes during the summer science camp.'
    r_heaps = derive(store,member_ref=ref('stack'),candidate='heaps',target='stacks',sentence=sent,lang='en',pos='noun')
    assert r_heaps.verdict=='valid_synonym' and r_heaps.cluster_id=='stack-heap'
    assert r_heaps.candidate_profile=='口语里常用来表示数量多'
    assert r_heaps.target_profile=='常指叠成一摞的书信等'

    r_piles = derive(store,member_ref=ref('stack'),candidate='piles',target='stacks',sentence=sent,lang='en',pos='noun')
    assert r_piles.verdict=='valid_synonym' and r_piles.cluster_id=='stack-pile'
    assert r_piles.candidate_profile=='指堆在一起的东西'

    r_sg = derive(store,member_ref=ref('stack'),candidate='heap',target='stacks',sentence=sent,lang='en',pos='noun')
    assert r_sg.verdict=='miss' and r_sg.relation=='form_conflict'

    strict = group('stack','stalk',cid='stack-stalk',kind='confusable')
    store.import_book('c1','1',[strict])
    assert derive(store,member_ref=ref('stack'),candidate='stalk',target='stacks',sentence=sent,lang='en',pos='noun').verdict=='miss'

    cond_a = group('wait','hold',cid='cond-for')
    cond_a['condition_rules'] = {'required_preposition':'for'}
    cond_b = group('wait','hold',cid='cond-with')
    cond_b['condition_rules'] = {'required_preposition':'with'}
    store.import_book('cond','1',[cond_a,cond_b])
    r_cond = decide(store,'wait','hold','We ___ for his reply.',pos='v.')
    assert r_cond.verdict=='valid_synonym' and r_cond.cluster_id=='cond-for'
    r_cond_miss = decide(store,'wait','hold','We ___ about his reply.',pos='v.')
    assert r_cond_miss.verdict=='miss'


def install(tmp_path, groups, *, name='test', sentence='Try the ___.', **ctx):
    db = DatabaseManager(seeds_dir=tmp_path/'empty')
    db.init_all()
    book = db.save_book('en','Isolated')
    # Only the target has a card. Other members are explicitly external.
    for g in groups:
        for m in g['members'][1:]:
            m['member_ref'] = dict(lang='en',headword=m['headword'],pos='n.',external_gloss='对照')
    word = dict(lang='en',headword=name,sense_uid=ref(name)['sense_uid'],gloss_zh='测试',pos='n.',
                extra_fields={'usages':[dict(id='u1',gloss_zh='测试',pos='n.')]},
                contexts=[dict(sentence=sentence,target_form=name,usage_id='u1',**ctx)])
    meta = dict(book_uid='b',title='Isolated',lang='en',version='1')
    data = exchange.decode_book_full(exchange.encode_book(meta,[word],groups))
    eid, = catalog.commit(db,'','en',book,decoded=data)['created_ids']
    entry = db.get_entry('custom',eid)
    card = db.get_card_by_entry('custom',eid,'concept_recall')
    return db,book,entry.contexts[0],card


def practice(db, answer, mode='zh'):
    p = Practice(db)
    batch = p.start(PracticeRequest(lang='en',scope='all',mode=mode))
    req = PracticeAction(round_id=batch['round_id'],index=0,action='answer',answers=[answer])
    return p.action(req)


def test_subgroup_roundtrip_recheck_and_rebinding(tmp_path):
    groups = [group('test','exam',cid='a'),group('test','trial',cid='b')]
    db,book,ctx,card = install(tmp_path,groups,subgroup_id='a')
    assert ctx.subgroup_id=='a'
    assert catalog.export_data(db,book)[1][0]['contexts'][0]['subgroup_id']=='a'
    assert [r['candidate'] for r in db.relations.checks_for(ctx.id)]==['exam']
    assert practice(db,'exam')['retry'] and not practice(db,'trial')['retry']
    db.revise_context(ctx.id,{'subgroup_id':'b'})
    assert [r['candidate'] for r in db.relations.checks_for(ctx.id)]==['trial']
    assert not practice(db,'exam')['retry'] and practice(db,'trial')['retry']
    assert db.get_card(card.card_id)==card


def test_bare_uses_reading_but_never_hidden_prompt_or_its_locks(tmp_path):
    db,_,ctx,card = install(tmp_path,[group('test','exam',kind='confusable')])
    fp = context_fingerprint(ctx.sentence,'test','u1',sense_uid='en:test')
    db.relations.put_lock(fp,'exam','allow')
    sm = SessionManager(db)
    assert not sm.submit_answer(card.card_id,ctx.id,'cloze',['exam'])['committed']
    result = sm.submit_answer(card.card_id,ctx.id,'bare_cue',['exam'])
    assert result['grade']['verdict']=='miss' and result['committed']


def test_denial_overrides_old_registration_and_allow_preserves_exact(tmp_path):
    db,_,ctx,card = install(tmp_path,[],valid_synonyms=['exam'])
    fp = context_fingerprint(ctx.sentence,'test','u1',sense_uid='en:test')
    db.relations.put_lock(fp,'exam','deny')
    assert practice(db,'Exam')['verdict']=='miss'
    db.relations.put_lock(fp,'test','deny')
    assert practice(db,'test')['verdict']=='exact'
    result = SessionManager(db).submit_answer(card.card_id,ctx.id,'cloze',['exam'])
    assert result['committed'] and not result['grade']['free_retry']


def test_strict_beats_typo_then_pin_note_is_safe_in_both_paths(tmp_path):
    db,_,ctx,card = install(tmp_path,[group('affect','effect',kind='confusable')],name='affect')
    assert practice(db,'effect')['verdict']=='miss'
    fp = context_fingerprint(ctx.sentence,'affect','u1',sense_uid='en:affect')
    db.relations.put_lock(fp,'effect','allow')
    db.relations.put_lock(fp,'effect','pin_note','特例提示；目标词是 affect。')
    p = practice(db,'effect')
    assert p['retry'] and '特例提示' in p['detail'] and 'affect' not in p['detail']
    sm = SessionManager(db)
    answer = sm.submit_answer(card.card_id,ctx.id,'cloze',['effect'])
    assert not answer['committed'] and answer['grade']['feedback_detail']==p['detail']
    assert answer['reveal_info'] is None and not answer['grade']['expected_answers']


def test_old_book_uses_candidate_ipa_and_personal_allow_is_not_book_history(tmp_path):
    db,_,ctx,card = install(tmp_path,[],name='airplane',sentence='She drew an ___ on paper.',valid_synonyms=['plane'])
    db.create_custom_entry(dict(lang='en',headword='plane',gloss_zh='飞机',ipa='/ˈpɫeɪn/'))
    sm = SessionManager(db)
    hit = sm.submit_answer(card.card_id,ctx.id,'cloze',['plane'])
    assert hit['grade']['verdict']=='miss' and 'form_conflict' in hit['grade']['diagnostics']
    db.add_synonym_whitelist(ctx.id,'Plane')
    assert sm.submit_answer(card.card_id,ctx.id,'cloze',['plane'])['grade']['free_retry']


@pytest.mark.parametrize('target,other,sentence,ipa', [
    ('big','large','We live in a ___ house.','/ˈɫɑɹdʒ/'),
    ('all right','OK','Are you ___ now?',''),
    ('response','reply','We got a ___ from the class.','/ɹɪˈplaɪ/'),
    ('advertisement','ad','This is an ___.','/æd/'),
])
def test_valid_old_alternatives_survive_local_checks(store,target,other,sentence,ipa):
    assert decide(store,target,other,sentence,ipa=ipa,legacy_allowed=True,pos='n.').verdict=='valid_synonym'


def test_mixed_family_and_unrelated_subgroups_never_override_the_selected_pair(store):
    family = dict(group('test','exam',cid='family',kind='confusable'),kind='Family',condition='')
    other = group('test','challenge',cid='other',kind='confusable')
    other['condition_rules'] = {'forbidden_left':['the']}
    store.import_book('a','1',[family,other,group('test','exam',family_id='family')])
    assert decide(store,'test','exam').verdict=='valid_synonym'
    assert decide(store,'test','challenge').verdict=='miss'


def test_german_ascii_is_opt_in_for_edges_and_locks(store):
    g = group('kennen','können',kind='confusable')
    g['lang'] = 'de'
    store.import_book('a','1',[g])
    kw = dict(member_ref=ref('kennen'),target='kennen',candidate='koennen',sentence=None,lang='de')
    assert derive(store,**kw).verdict=='unknown'
    assert derive(store,**kw,ascii_ok=True).relation=='confusable'
    store.put_lock('fp','können','allow')
    assert derive(store,**kw,ascii_ok=True,fingerprint='fp').verdict=='valid_synonym'
    assert derive(store,**kw,fingerprint='fp').verdict=='unknown'


def test_german_homographic_senses_do_not_mislabel_bad_inflection(store):
    from types import SimpleNamespace
    from app.core.models import AppSettings, ContextItem, EntryItem
    from app.core.relation_grading import apply_relations
    from app.plugins.german import GermanPlugin

    dish = dict(sense_uid='lr:de:a2:gericht-dish',usage_id='main')
    court = dict(sense_uid='lr:de:b1:gericht-court',usage_id='main')
    members = [
        dict(anchor='court',member_ref=court,headword='das Gericht',pos='noun',
             morphology={'gender':'das','lemma':'Gericht','plural':'Gerichte'},
             profile='法官依据法律作出裁决的机关'),
        dict(anchor='dish',member_ref=dish,headword='das Gericht',pos='noun',
             morphology={'gender':'das','lemma':'Gericht','plural':'Gerichte'},
             profile='餐桌上端出来的已做好菜肴'),
    ]
    store.import_book('de-homographs','1',[dict(
        cluster_id='de:gericht-homographs',lang='de',kind='Subgroup',condition='同形异义',
        members=members,relations=[{'from':'court','to':'dish','type':'confusable'}]
    )])
    entry = EntryItem(id='dish',lang='de',headword='das Gericht',pos='noun',
                      sense_uid=dish['sense_uid'],morphology=members[1]['morphology'],
                      extra_fields={'bridge_lang':'en','gloss_policy':'bridge_only',
                                    'usages':[dict(id='main',pos='noun',gloss_en='prepared dish',
                                                   gloss_zh='',gloss_l2='')]})
    ctx = ContextItem(id='menu',entry_id=entry.id,usage_id='main',target_form='die Gerichte',
                      sentence='Auf der Karte stehen ___ aus dem Süden.')
    answers, settings = ['das Gerichte'], AppSettings()
    grade = GermanPlugin().grade(answers,entry,ctx,'concept_recall',settings)
    hit = apply_relations(SimpleNamespace(relations=store),grade,entry,ctx,answers,settings,bare=False)
    assert hit.verdict == 'form_slip' and hit.suggested_rating == 2 and hit.require_retype
    assert 'gender_error' in hit.diagnostics and '法官' not in hit.feedback_detail


def test_german_homograph_guard_keeps_different_headword_confusables(store):
    lake = dict(sense_uid='de:see-lake',usage_id='u1')
    sea = dict(sense_uid='de:see-sea',usage_id='u1')
    members = [
        dict(anchor='lake',member_ref=lake,headword='der See',pos='noun',
             morphology={'gender':'der','lemma':'See','plural':'Seen'},profile='内陆湖泊'),
        dict(anchor='sea',member_ref=sea,headword='die See',pos='noun',
             morphology={'gender':'die','lemma':'See','plural':'Seen'},profile='广阔海洋'),
    ]
    store.import_book('de-see','1',[dict(
        cluster_id='de:see',lang='de',kind='Subgroup',condition='湖泊与海洋',members=members,
        relations=[{'from':'lake','to':'sea','type':'confusable'}]
    )])
    hit = derive(store,member_ref=lake,target='der See',candidate='die See',
                 sentence='Dort ist ___.',lang='de',
                 target_morph=members[0]['morphology'],pos='noun')
    assert hit.verdict=='miss' and hit.relation=='confusable'
    for answer in ('See', 'das See'):
        assert derive(store,member_ref=lake,target='der See',candidate=answer,
                      sentence='Dort ist ___.',lang='de').verdict=='unknown'


def test_german_prefixless_answer_does_not_identify_separable_verb(store):
    g = group('halten','einhalten',kind='confusable')
    g['lang'] = 'de'
    g['members'][0].update(pos='verb',morphology=dict(infinitive='halten',pres_3sg='hält'))
    g['members'][1].update(pos='verb',morphology=dict(infinitive='einhalten',prefix='ein',pres_3sg='hält ein'))
    store.import_book('de','1',[g])
    kw = dict(member_ref=ref('halten'),target='hielt',sentence='Der Bus ___ hier.',lang='de')
    for answer in ('halten','hält'):
        assert derive(store,candidate=answer,**kw).verdict=='unknown'
    for answer in ('einhalten','hält ein'):
        assert derive(store,candidate=answer,**kw).relation=='confusable'


def test_binding_cannot_bypass_independent_strict_pair(store):
    store.import_book('a','1',[group('test','trial',cid='selected'),
                               group('test','trial',cid='strict',kind='confusable')])
    assert decide(store,'test','trial',subgroup_id='selected').verdict=='miss'
    store.put_lock('slot','trial','allow')
    assert decide(store,'test','trial',subgroup_id='selected',fingerprint='slot').verdict=='valid_synonym'


def test_revised_bare_policy_is_shared_by_both_paths(tmp_path):
    db,_,ctx,card = install(tmp_path,[group('test','exam',allow_bare=False,context_required=True)])
    db.revise_entry(card.entry_id,{'gloss_l2':'an assessment'})
    sm = SessionManager(db)
    assert sm.submit_answer(card.card_id,ctx.id,'bare_cue',['exam'])['grade']['free_retry']
    assert practice(db,'exam','bare')['retry']
    db.relations.revise('g',{'relations':[{'from':'test','to':'exam','type':'confusable'}]})
    assert practice(db,'exam','bare')['verdict']=='miss'
    assert sm.submit_answer(card.card_id,ctx.id,'bare_cue',['exam'])['grade']['verdict']=='miss'


def test_bare_near_synonym_grants_free_retry_without_stage_demotion(tmp_path):
    g = group('pastor','minister',kind='near',allow_bare=False,context_required=True)
    g['members'][0]['profile'] = '基督教负责管理堂会与带领敬拜的牧师'
    g['members'][1]['profile'] = '获准主持宗教仪式的牧师或神职人员'
    db,_,ctx,card = install(tmp_path,[g],name='pastor',sentence='Two young ___ spoke together.')
    card.lifecycle_state = 'active'
    card.stage = 3
    db.update_card(card)
    sm = SessionManager(db)
    retry = sm.submit_answer(card.card_id,ctx.id,'bare_cue',['minister'])
    assert not retry['committed']
    assert retry['grade']['verdict'] == 'valid_synonym' and retry['grade']['free_retry'] is True
    assert '获准主持宗教仪式的牧师或神职人员' in retry['grade']['feedback_detail']
    assert '基督教负责管理堂会与带领敬拜的牧师' in retry['grade']['feedback_detail']
    assert db.get_card(card.card_id).stage == 3
    ok = sm.submit_answer(card.card_id,ctx.id,'bare_cue',['pastor'],attempt_number=2)
    assert ok['committed'] and ok['grade']['verdict'] == 'exact' and ok['recall']['retry'] is True


def test_rebind_retires_only_the_old_slots_lock(tmp_path):
    db,_,ctx,_ = install(tmp_path,[group('test','exam',cid='a'),group('test','trial',cid='b')],subgroup_id='a')
    fp = db.relations.checks_for(ctx.id)[0]['context_fingerprint']
    db.relations.put_lock(fp,'Other','allow')
    assert practice(db,'other')['retry']
    assert not practice(db,'trial')['retry']
    db.revise_context(ctx.id,{'subgroup_id':''})
    assert db.relations.pending_locks()[0]['context_fingerprint']==fp
    assert not practice(db,'other')['retry']
    assert practice(db,'trial')['retry']


@pytest.mark.parametrize('tag,visible',[('美式',True),('test',False),('exam',False),('不能显示太长的提示标签',False)])
def test_equiv_network_tag_without_answer_or_profile(tmp_path,tag,visible):
    g = group('test','exam',kind='equiv')
    g['members'][0]['cue_tag'] = tag
    db,_,ctx,card = install(tmp_path,[g])
    p = Practice(db)
    sm = SessionManager(db)
    sm.complete_stage0(card.card_id)
    cue = sm.next_item(lang='en')['cue']
    for field in [cue['gloss_zh'],p.start(PracticeRequest(lang='en',scope='all',mode='zh'))['questions'][0]['gloss']]:
        assert (tag in field)==visible
        assert '特点' not in field
    assert not cue['encode_preview'] and 'relation_groups' not in str(cue)


def test_practice_and_study_group_retry_streak_and_reveal(tmp_path):
    db,_,ctx,card = install(tmp_path,[group('test','exam',kind='equiv')])
    p = Practice(db)
    batch = p.start(PracticeRequest(lang='en',scope='all',mode='zh'))
    req = PracticeAction(round_id=batch['round_id'],index=0,action='answer',answers=['exam'])
    sm = SessionManager(db)
    for n in range(2):
        retry = p.action(req)
        hit = sm.submit_answer(card.card_id,ctx.id,'cloze',['exam'])
        assert not hit['committed'] and retry['detail']==hit['grade']['feedback_detail']
        assert retry['detail'].count('词长')==n and 'test' not in retry['detail']
    assert p.action(req.model_copy(update={'action':'reveal'}))['verdict']=='revealed'
    assert sm.submit_answer(card.card_id,ctx.id,'cloze',['exam'],reveal=True)['grade']['diagnostics']==['revealed']


@pytest.mark.parametrize('target,answer,sentence,expected', [
    ('wished','hoped for','He ___ for a new bike.','miss'),
    ('familiar','used to','You will be ___ with the new rules.','miss'),
    ('continue','go on','Please ___ with your story.','valid_synonym'),
    ('continued','went on','The rain ___ for days.','valid_synonym'),
    ('hunted','searched','I ___ through every drawer.','valid_synonym'),
    ('require','need','This soup will ___ more salt.','valid_synonym'),
])
def test_historical_phrase_boundaries(store,target,answer,sentence,expected):
    assert decide(store,target,answer,sentence,legacy_allowed=True,pos='v.').verdict==expected


def test_german_article_contrast_is_directional_and_cloze_lock_stays_local(tmp_path):
    db = DatabaseManager(seeds_dir=tmp_path/'empty')
    db.init_all()
    book = db.save_book('de','See')
    words, members = [], []
    for uid,term,gloss in [('lake','der See','湖'),('sea','die See','海')]:
        words.append(dict(lang='de',headword=term,sense_uid=uid,gloss_zh=gloss,gloss_l2='Gewässer',pos='n.',
                          contexts=[dict(sentence='Dort ist ___.',target_form=term)]))
        members.append(dict(member_ref=dict(sense_uid=uid,usage_id='default'),anchor=uid,profile=gloss))
    g = dict(lang='de',cluster_id='See',kind='Subgroup',condition='水域对照',members=members,
             relations=[{'type':'confusable','from':'lake','to':'sea'}])
    meta = dict(book_uid='de:probe',lang='de',title='probe')
    data = exchange.decode_book_full(exchange.encode_book(meta,words,[g]))
    ids = catalog.commit(db,'','de',book,decoded=data)['created_ids']
    sm = SessionManager(db)
    for eid,word,other in zip(ids,words,reversed(words),strict=True):
        ctx, = db.get_entry('custom',eid).contexts
        card = db.get_card_by_entry('custom',eid,'concept_recall')
        for mode in ['cloze','bare_cue']:
            hit = sm.submit_answer(card.card_id,ctx.id,mode,[other['headword']])
            assert hit['committed'] and 'confusable' in hit['grade']['diagnostics']
            assert f"你写的词：{other['gloss_zh']}；目标词：{word['gloss_zh']}" in hit['grade']['feedback_detail']
        fp = db.relations.checks_for(ctx.id)[0]['context_fingerprint']
        db.relations.put_lock(fp,other['headword'],'allow')
        assert sm.submit_answer(card.card_id,ctx.id,'cloze',[other['headword']])['grade']['free_retry']
        assert sm.submit_answer(card.card_id,ctx.id,'cloze',[word['headword']])['grade']['verdict']=='exact'
    for mode in ['zh','bare']:
        p = Practice(db)
        batch = p.start(PracticeRequest(lang='de',scope='all',mode=mode))
        assert len(batch['questions'])==2
        for i,q in enumerate(p._rounds[batch['round_id']]):
            answer = next(w['headword'] for w in words if w['sense_uid']!=q.entry.sense_uid)
            result = p.action(PracticeAction(round_id=batch['round_id'],index=i,action='answer',answers=[answer]))
            assert result['retry']==(mode=='zh')


def test_holdout_uses_own_group_and_lock_scope_across_retry_and_resume(tmp_path):
    db = DatabaseManager(seeds_dir=tmp_path/'empty')
    db.init_all()
    book = db.save_book('en','isolated')

    def ctx(sentence,subgroup_id):
        return dict(sentence=sentence,target_form='test',blank_answers=['test'],translation_zh='测试',
                    usage_id='u1',subgroup_id=subgroup_id)

    word = dict(lang='en',headword='test',sense_uid='t',gloss_zh='测试',gloss_l2='assessment',pos='n.',
                extra_fields={'usages':[dict(id='u1',pos='n.',gloss_zh='测试')]},
                contexts=[ctx('I took the ___.','exam')],holdout=ctx('We ran the ___ twice.','trial'))
    groups = [dict(cluster_id=t,lang='en',kind='Subgroup',condition='同一语境',relations=[dict(type='near')],
                   members=[dict(member_ref=dict(sense_uid='t',usage_id='u1')),
                            dict(member_ref=dict(lang='en',headword=t,pos='n.',external_gloss='测试'))])
              for t in ('exam','trial')]
    meta = dict(book_uid='en:probe',title='probe',lang='en',course_schema=holdouts.COURSE_SCHEMA)
    data = exchange.decode_book_full(exchange.encode_book(meta,[word],groups))
    eid, = catalog.commit(db,'','en',book,decoded=data)['created_ids']
    sm = SessionManager(db)
    card = db.get_card_by_entry('custom',eid,'concept_recall')
    sm.set_card_familiarity(card.card_id,custom_days=90)
    card = db.get_card(card.card_id)
    when = datetime.now(timezone.utc)-timedelta(seconds=1)
    card.due_at = card.fsrs_state['due'] = when.isoformat()
    card.fsrs_state['last_review'] = (when-timedelta(days=90)).isoformat()
    db.update_card(card)
    training, = db.get_entry('custom',eid).contexts
    fp = db.relations.checks_for(training.id)[0]['context_fingerprint']
    db.relations.put_lock(fp,'trial','deny')
    cue = sm.next_item(lang='en')['cue']
    assert cue['is_holdout'] and 'trial' not in str(cue)
    turn = {k:cue[k] for k in ('card_id','context_id','mode','question_id','submission_id')}
    retry = sm.submit_answer(**turn,user_answers=['trial'])
    assert retry['grade']['free_retry'] and not retry['committed'] and retry['reveal_info'] is None
    assert sm.submit_answer(**turn,user_answers=['trial'])==retry
    turn['submission_id'] = retry['next_submission_id']
    hit = SessionManager(db).submit_answer(**turn,user_answers=['exam'])
    assert hit['committed'] and hit['grade']['verdict']=='miss' and hit['recall']['holdout']
