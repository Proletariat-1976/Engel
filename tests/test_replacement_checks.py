"""Minimal pairs: change one visible constraint at a time, never call online services."""

import pytest

from app.core import replacement_de as german
from app.core import catalog, exchange
from app.core.database import DatabaseManager
from app.core.practice import Practice, PracticeAction, PracticeRequest
from app.core.session import SessionManager

from app.core.relations import check_english_replacement as en, check_german_replacement as de


@pytest.mark.parametrize('sentence,target,good,bad,pos', [
    ('She ___ the report yesterday.', 'wrote', 'finished', 'finishes', 'v.'),
    ('She ___ the report yesterday.', 'finished', 'wrote', 'written', 'v.'),
    ('The meeting has ___.', 'started', 'begun', 'began', 'verb'),
    ('They are ___ the trip.', 'planning', 'organizing', 'organized', 'v.'),
    ('She ___ every morning.', 'runs', 'jogs', 'jog', 'verb'),
    ('We will ___ tomorrow.', 'start', 'begin', 'began', 'v.'),
    ('He ___ the habit.', 'gave up', 'quit', 'quitting', 'v.'),
    ('I saw two ___.', 'kids', 'children', 'child', 'n.'),
    ('These ___ are fast.', 'cars', 'vehicles', 'vehicle', 'noun'),
    ('Each ___ is different.', 'person', 'child', 'children', 'n.'),
    ('We ___ for his reply.', 'wait', 'hope', 'await', 'verb'),
    ('She ___ to me.', 'replied', 'responded', 'answered', 'v.'),
    ('We ___ on them.', 'depend', 'rely', 'trust', 'v.'),
    ('They ___ the payment.', 'awaited', 'expected', 'waited', 'verb'),
])
def test_english_visible_form(sentence,target,good,bad,pos):
    assert en(sentence,good,target,part_of_speech=pos).verdict=='valid_synonym'
    assert en(sentence,bad,target,part_of_speech=pos).verdict=='miss'


@pytest.mark.parametrize('word,ipa,article', [('hour','/ˈaʊɚ/','an'), ('user','/ˈjuːzɚ/','a'),
    ('engineer','[ˌɛn.dʒəˈnɪɹ]','an'), ('room','/ɹum/','a'), ('once','/wʌns/','a'), ('MBA','ˌɛm.biːˈeɪ','an')])
def test_english_sound_not_spelling(word,ipa,article):
    for a in ('a','an'):
        assert en(f'It is {a} ___.',word,'thing',ipa=ipa).verdict==('valid_synonym' if a==article else 'miss')
    assert en('It is a ___.',word,'thing').verdict=='unknown'


ROOM = dict(lemma='Raum',gender='der',plural='Räume')
ZIMMER = dict(lemma='Zimmer',gender='das',plural='Zimmer')


@pytest.mark.parametrize('sentence,target,candidate,ok', [
    ('Wir treffen uns in einem ___.','Zimmer','Raum',True),
    ('Ich brauche ein ___.','Zimmer','Raum',False),
    ('Ein ___ ist frei.','Zimmer','Raum',True),
    ('Ein großes ___ ist frei.','Zimmer','Raum',False),
    ('Wir sind in einem großen ___.','Zimmer','Raum',True),
    ('Wir brauchen ein kleines ___.','Zimmer','Raum',False),
    ('Wir brauchen ein sehr kleines ___.','Zimmer','Raum',False),
    ('Großes ___ gesucht.','Zimmer','Raum',False),
    ('Wir brauchen ein ___.','Zimmer','Raum',False),
    ('Die Familie braucht ___ ___.','ein ... Zimmer','einen Raum',True),
    ('Wir sind im kleinen ___.','Zimmer','Raum',True),
    ('Wir gehen ins kleine ___.','Zimmer','Raum',False),
    ('Wir gehen in ein ___.','Zimmer','Raum',False),
    ('Es gibt ein ___.','Zimmer','Raum',False),
    ('Ich brauche ___ ___.','ein ... Zimmer','einen Raum',True),
    ('Ich brauche ___ ___.','ein ... Zimmer','ein Raum',False),
    ('Ich brauche ___ ___.','ein ... Zimmer','einem Raum',False),
    ('Ich brauche ___ ___.','ein ... Zimmer','einen Räume',False),
    ('Ich brauche ___ ___.','ein ... Zimmer','keinen Raum',False),
    ('Ich brauche ___ ___.','ein ... Zimmer','den Raum',False),
    ('Ich brauche ein ___.','Zimmer','ein Raum',False),
    ('Ich brauche ___.','ein Zimmer','einen Raum',True),
    ('In den ___ ist es kalt.','Zimmern','Räumen',True),
    ('In den ___ ist es kalt.','Zimmern','Räume',False),
    ('Die ___ sind hell.','Zimmer','Räume',True),
    ('Die ___ sind hell.','Zimmer','Raum',False),
    ('Die Tür des ___ ist offen.','Zimmers','Raumes',True),
    ('Die Tür des ___ ist offen.','Zimmers','Raum',False),
])
def test_german_surface_not_gender_equality(sentence,target,candidate,ok):
    decision = de(sentence,candidate,target,candidate_morph=ROOM,target_morph=ZIMMER)
    assert decision.verdict==('valid_synonym' if ok else 'miss'),decision


@pytest.mark.parametrize('sentence,target,candidate,cm,tm,ok', [
    ('Ich ___ meinem Freund.','helfe','unterstütze',{'case_gov':'Akk'}, {},False),
    ('Ich ___ meinem Freund.','helfe','unterstütze',{}, {},False),
    ('Ich ___ ihn.','unterstütze','helfe',{'case_gov':'Dat'}, {},False),
    ('Ich ___ ihm.','helfe','antworte',{'case_gov':'Dat'}, {},True),
    ('Ich ___ dir.','helfe','unterstütze',{'case_gov':'Akk'}, {},False),
    ('Ich ___ euch.','helfe','unterstütze',{'case_gov':'Akk'}, {'case_gov':'Dat'},True),
    ('Ich ___ auf den Bus.','warte','denke',{'case_gov':'an + Akk'}, {'case_gov':'auf + Akk'},False),
    ('Ich ___ auf den Bus.','warte','hoffe',{'case_gov':'auf + Akk'}, {},True),
    ('Ich ___ auf den Bus.','warte','erwarte',{'case_gov':'Akk'}, {'case_gov':'auf + Akk'},False),
    ('Ich ___ ihr.','helfe','unterstütze',{'case_gov':'Akk'}, {},False),
    ('Ich ___ meiner Freundin.','helfe','unterstütze',{'case_gov':'Akk'}, {},False),
    ('Ich ___ meinen Freund.','unterstütze','helfe',{'case_gov':'Dat'}, {},False),
    ('... weil ich meinem Freund ___.','helfe','unterstütze',{'case_gov':'Akk'}, {},False),
    ('Der Unterricht ___ um acht Uhr an.','fängt','beginnt',{}, {'prefix':'an'},False),
    ('Der Unterricht ___ um acht Uhr an!','fängt','beginnt',{}, {},False),
    ('Der Unterricht ___ am Montag.','beginnt','startet',{}, {},True),
    ('Der Unterricht ___ an diesem Tag.','beginnt','startet',{}, {},True),
    ('Der Unterricht ___ um acht Uhr.','beginnt','fängt',{'prefix':'an','separable':True}, {},False),
    ('Er ___ sich auf den Tag.','freut','erwartet',{'case_gov':'Akk'}, {'reflexive':True},False),
])
def test_german_government_and_outside_components(sentence,target,candidate,cm,tm,ok):
    decision = de(sentence,candidate,target,candidate_morph=cm,target_morph=tm)
    assert decision.verdict==('valid_synonym' if ok else 'miss'),decision


def packet(lang,word,other,sentence,target,pos,tm,cm):
    meta = dict(title='isolated',book_uid='probe',lang=lang,version='1',source='',license_text='')
    ctx = dict(sentence=sentence,target_form=target,blank_answers=target.split(' ... '),translation_zh='例句')
    entry = dict(lang=lang,headword=word,sense_uid='probe:1',pos=pos,morphology=tm,gloss_zh='目标',
                 gloss_l2='target' if lang=='en' else 'Ziel',contexts=[ctx])
    members = [dict(member_ref=dict(sense_uid='probe:1',usage_id='default'),profile='目标特点'),
               dict(member_ref=dict(lang=lang,headword=other,pos=pos,external_gloss='对照'),morphology=cm,profile='候选特点')]
    g = dict(cluster_id='probe:g',kind='Subgroup',condition='同一语境',lang=lang,members=members,relations=[dict(type='near')])
    return exchange.encode_book(meta,[entry],[g])


START = dict(infinitive='anfangen',separable=True,prefix='an',pres_3sg='fängt an',praeteritum='fing an')
BEGIN = dict(infinitive='beginnen',pres_3sg='beginnt',praeteritum='begann')


@pytest.mark.parametrize('args,answer,ok',[
    (('en','start','begin','It has ___.','started','v.',{},{}),'begun',True),
    (('en','start','begin','It has ___.','started','v.',{},{}),'began',False),
    (('en','kid','child','I saw two ___.','kids','n.',{},{}),'children',True),
    (('en','kid','child','I saw two ___.','kids','n.',{},{}),'child',False),
    (('en','wait','await','We ___ for his reply.','waited','v.',{},{}),'awaited',False),
    (('en','react','respond','The crowd ___ with anger.','reacted','v.',{},{}),'responded',True),
    (('de','das Zimmer','der Raum','In einem großen ___ sitzen wir.','Zimmer','Nomen',ZIMMER,ROOM),'Raum',True),
    (('de','das Zimmer','der Raum','Ich brauche ein ___.','Zimmer','Nomen',ZIMMER,ROOM),'Raum',False),
    (('de','das Zimmer','der Raum','Ich brauche ___ ___.','ein ... Zimmer','Nomen',ZIMMER,ROOM),'einen ... Raum',True),
    (('de','das Zimmer','der Raum','Ich brauche ___ ___.','ein ... Zimmer','Nomen',ZIMMER,ROOM),'ein ... Raum',False),
    (('de','helfen','unterstützen','Ich ___ meinem Freund.','helfe','Verb',{'case_gov':'Dat'},{'case_gov':'Akk'}),'unterstütze',False),
    (('de','helfen','unterstützen','Ich ___ euch.','helfe','Verb',{'case_gov':'Dat'},{'case_gov':'Akk'}),'unterstütze',True),
    (('de','anfangen','beginnen','Der Unterricht ___ um acht Uhr an.','fängt','Verb',START,BEGIN),'beginnt',False),
    (('de','beginnen','anfangen','Der Unterricht ___ um acht Uhr.','beginnt','Verb',BEGIN,START),'fängt',False),
    (('de','beginnen','anfangen','Der Unterricht ___ um acht Uhr.','beginnt','Verb',BEGIN,START),'fängt an',False),
])
def test_import_projection_and_both_grading_paths(tmp_path,args,answer,ok):
    db = DatabaseManager(seeds_dir=tmp_path/'empty')
    db.init_all()
    lang = args[0]
    data = exchange.decode_book_full(packet(*args))
    book = db.save_book(lang,'probe')
    eid, = catalog.commit(db,'',lang,book,decoded=data)['created_ids']
    ctx, = db.get_entry('custom',eid).contexts
    actual, = db.relations.checks_for(ctx.id)
    if ok:
        assert actual['candidate']==answer.replace(' ... ',' ')
        assert actual['verdict']=='valid_synonym'
    elif actual['candidate']==answer:
        assert actual['verdict']=='miss'
    answers = answer.split(' ... ')
    p = Practice(db)
    batch = p.start(PracticeRequest(lang=lang,scope='all',mode='zh'))
    result = p.action(PracticeAction(round_id=batch['round_id'],index=0,action='answer',answers=answers))
    assert result['retry']==ok,result
    card = db.get_card_by_entry('custom',eid,'concept_recall')
    grade = SessionManager(db).submit_answer(card.card_id,ctx.id,'cloze',answers)['grade']
    assert grade['verdict']==('valid_synonym' if ok else 'miss'),grade
    assert ('near' if ok else 'form_conflict') in grade['diagnostics']


def test_declared_and_indexed_forms_do_not_cross_tenses():
    assert de('Der Kurs ___ an.','begann','fängt',candidate_morph=BEGIN,target_morph=START).verdict=='miss'
    assert de('Der Kurs ___ heute.','begann','beginnt',candidate_morph=BEGIN,target_morph=BEGIN).verdict=='miss'
    assert de('Ich ___ heute.','beginnt','beginne',candidate_morph=BEGIN,target_morph=BEGIN).verdict=='miss'
    assert de('Ich ___ dir.','helfe','antworte',candidate_morph={'case_gov':'Dat'},
              condition={'required_case':'Akk'}).verdict=='miss'
    assert en('I ___ him.','await','expect',part_of_speech='v.',condition={'required_preposition':'for'}).verdict=='miss'
    assert en('We will ___ today.','began','start',part_of_speech='v.',historical=True).verdict=='miss'


def test_adjacent_prepositions_need_context_not_automatic_rejection():
    for sentence,word,target,prep in [('Please ___ with your story.','go on','continue','with'),
                                      ('The rain ___ for days.','went on','continued','for')]:
        assert en(sentence,word,target,part_of_speech='v.').verdict=='unknown'
        assert en(sentence,word,target,part_of_speech='v.',condition={'required_preposition':prep}).verdict=='valid_synonym'


def test_de_prefix_positions_and_ambiguity_with_corpus(monkeypatch):
    # Synthetic forms use the same labels as Kaikki, including a homograph
    # between second person plural and third person singular.
    rows = {'anfangen':{'fangt an':['pres2p'],'fängt an':['pres3s'],'anfängt':['pres3s:sub']},
            'beginnen':{'beginnt':['pres2p','pres3s']}}
    monkeypatch.setattr(german,'_lookup',lambda lemma:rows[lemma])
    assert german.surfaces('Der Unterricht ___ um acht Uhr.','beginnt',BEGIN,START)==['fängt']
    assert de('Der Unterricht ___ um acht Uhr.','anfängt','beginnt',candidate_morph=START,target_morph=BEGIN).verdict=='miss'
    assert de('Ich weiß, wann er beginnt, weil er früh ___.','anfängt','beginnt',candidate_morph=START,target_morph=BEGIN).verdict=='valid_synonym'
