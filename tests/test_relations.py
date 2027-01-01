"""Isolated tests for the independently persisted lexical relation network."""
from app.core.exchange import decode_book, decode_book_full, encode_book
from app.core.relations import (RelationStore, check_english_replacement, check_german_replacement,
                                context_fingerprint, derive, validate_network)


def group(cid='en:take:1', *, kind='Subgroup', members=None, source='fixture'):
    return {'cluster_id':cid,'kind':kind,'lang':'en','source_book_uid':source,'version':1,
            'condition':'event sense' if kind=='Subgroup' else '',
            'members':members or [{'member_ref':{'sense_uid':'en.take','usage_id':'u1'},'profile':'take'}],
            'relations':[{'type':'near','from':'take','to':'grab'}]}


def test_store_lifecycle_locks_history_and_protection(tmp_path):
    store=RelationStore(tmp_path/'relations.db')
    cluster=group(members=[
        {'member_ref':{'sense_uid':'en.take','usage_id':'u1'},'profile':'take intentionally'},
        {'member_ref':{'sense_uid':'en.grab','usage_id':'u1','headword':'grab'},'profile':'grab physically'},
    ])
    assert store.import_book('fixture','1',[cluster])=={'imported':1,'changed':1,'protected':0}
    ref={'sense_uid':'en.take','usage_id':'u1'}
    assert len(store.groups_for(ref,'en'))==1
    fp=context_fingerprint('She ___ the bag.','took','u1')
    decision=derive(store,member_ref=ref,sentence='She ___ the bag.',candidate='grabbed',target='took',lang='en',fingerprint=fp)
    assert decision.verdict=='valid_synonym'
    store.put_lock(fp,'grabbed','deny','exact frame')
    assert derive(store,member_ref=ref,sentence='She ___ the bag.',candidate='grabbed',target='took',lang='en',fingerprint=fp).verdict=='miss'
    store.set_legacy_state(fp,'snatched','confirmed_deny','fixture')
    assert derive(store,member_ref=ref,sentence='She ___ the bag.',candidate='snatched',target='took',lang='en',fingerprint=fp).verdict=='miss'
    store.mark_context_changed(fp)
    assert store.entry_is_protected('en.take') is False
    store.mark_entry_edited('en.take',{'gloss':'user text'})
    assert store.entry_is_protected('en.take')
    store.revise('en:take:1',{'version':2})
    assert store.uninstall_book('fixture')==0  # user-edited clusters survive uninstall
    assert store.groups_for(ref,'en')


def test_family_is_display_only_and_subgroup_requires_condition(tmp_path):
    store=RelationStore(tmp_path/'relations.db')
    family=group('en:family',kind='Family')
    store.import_book('fixture','1',[family])
    result=derive(store,member_ref={'sense_uid':'en.take','usage_id':'u1'},sentence='She ___ it.',
                  candidate='grabbed',target='took',lang='en')
    assert result.verdict=='unknown'
    invalid=group('en:bad')
    invalid['condition']=''
    try:
        validate_network({'clusters':[invalid]})
    except ValueError:
        pass
    else:
        raise AssertionError('Subgroup without condition must be rejected')


def test_language_specific_local_checks():
    assert check_english_replacement('It is a ___.','honor','honor',ipa='ˈɑnər').verdict=='miss'
    assert check_english_replacement('We ___ for his reply.','depend','wait',part_of_speech='verb').verdict=='miss'
    assert check_german_replacement('Ich brauche ein ___','Raum','Zimmer',
                                    candidate_morph={'gender':'der'}).verdict=='miss'
    assert check_german_replacement('Wir treffen uns in einem ___','Raum','Zimmer',
                                    candidate_morph={'gender':'der'}).verdict=='valid_synonym'


def test_vbook_legacy_and_network_roundtrip():
    meta={'title':'test','lang':'en','book_uid':'fixture.book','version':'1'}
    entry={'lang':'en','sense_uid':'fixture.sense','headword':'test','contexts':[]}
    legacy=encode_book(meta,[entry])
    assert decode_book(legacy)[0]['book_uid']=='fixture.book'
    clusters=[group('fixture.cluster',members=[{'member_ref':{'sense_uid':'fixture.sense','usage_id':'u1'},'profile':'test'}])]
    current=encode_book(meta,[entry],clusters)
    assert decode_book(current)==decode_book(legacy)
    assert decode_book_full(current)[2][0]['cluster_id']=='fixture.cluster'


def test_german_explicit_groups_only_compare_direct_neighbours(tmp_path):
    store = RelationStore(tmp_path/'relations.db')
    members = [dict(anchor=k, headword=w, member_ref=dict(sense_uid='de.'+k, usage_id='u1'))
               for k,w in zip('abc', ('schützen','sichern','speichern'))]
    group = dict(cluster_id='de.poly', kind='Subgroup', lang='de', members=members,
                 condition='Sicherheit', explicit_only=True,
                 relations=[{'from':a,'to':b,'type':'near'} for a,b in [('b','a'),('b','c')]])
    store.import_book('fixture.de','1',[group])
    installed = {'de.a','de.b','de.c'}
    for index,expected in enumerate([{'schützen','sichern'}, {'schützen','sichern','speichern'}, {'sichern','speichern'}]):
        [visible] = store.visible_groups(members[index]['member_ref'], 'de', installed)
        assert {m['headword'] for m in visible['members']} == expected
    assert not store.visible_groups(members[0]['member_ref'], 'de', installed-{'de.b'})
    assert derive(store,member_ref=members[0]['member_ref'],target='schützen',lang='de',
                  sentence=None,candidate='speichern').verdict=='unknown'
