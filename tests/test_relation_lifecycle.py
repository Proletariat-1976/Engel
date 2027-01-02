"""Exercise the same import transaction as the desktop, with private databases only."""
import base64
import io
import json
import hashlib
import os
from zipfile import ZipFile, ZIP_DEFLATED

import pytest
from fastapi.testclient import TestClient

from app.api.server import create_app
from app.core import archive, catalog, exchange
from app.core.database import DatabaseManager
from app.core.relations import RelationStore, context_fingerprint


@pytest.fixture
def db(tmp_path):
    db = DatabaseManager(seeds_dir=tmp_path / 'empty')
    db.init_all()
    return db


def word(name, sentence='I see a ___.', **fields):
    return dict(lang='en', headword=name, sense_uid='en.' + name, gloss_zh='测试', pos='n.',
                extra_fields={'usages': [dict(id='u1', pos='n.', gloss_zh='测试')]},
                contexts=[dict(sentence=sentence, target_form=name, usage_id='u1')], **fields)


def ref(name):
    return dict(sense_uid='en.' + name, usage_id='u1')


def group(*names, cid='g', version=1):
    return dict(lang='en', kind='Subgroup', condition='同一事物', cluster_id=cid, version=version,
                members=[dict(member_ref=ref(n), profile=n + ' profile') for n in names],
                relations=[dict(type='near', **{'from': names[0], 'to': n}) for n in names[1:]])


def packet(uid, words, groups, version='1'):
    meta = dict(title='test', lang='en', book_uid=uid, version=version, course_schema='four-plus-one-v1')
    return exchange.decode_book_full(exchange.encode_book(meta, words, groups))


def install(db, book, data, **kw):
    return catalog.commit(db, '', 'en', book_id=book, decoded=data, **kw)


def members(store, name='bank'):
    return [m['member_ref']['sense_uid'] for g in store.groups_for(ref(name)) for m in g['members']]


def test_source_merge_rollback_version_and_export(tmp_path):
    store = RelationStore(tmp_path/'net.db')
    a = group('bank', 'edge')
    b = group('bank', 'shore', version=2)
    b['members'][0]['profile'] = 'new'
    store.import_book('B','2',[b])
    store.import_book('A','1',[a])
    assert set(members(store)) == {'en.bank','en.edge','en.shore'}
    assert store.groups_for(ref('bank'))[0]['members'][0]['profile'] == 'new'
    assert len(store.export_book('B')[0]['members']) == 2
    assert store.import_book('A','1',[a])['changed'] == 0
    assert store.uninstall_book('B') == 0
    assert members(store) == ['en.bank','en.edge']
    assert store.groups_for(ref('bank'))[0]['members'][0]['profile'] == 'bank profile'
    assert not store.groups_for(ref('shore'))
    assert store.uninstall_book('A') == 1


def test_cross_book_late_install_aliases_slot_recheck_and_uninstall(db):
    a, b = db.save_book('en','A'), db.save_book('en','B')
    bdata = packet('B',[word('shore')],[group('bank','shore')])
    install(db,b,bdata)
    assert not db.relations.groups_for(ref('bank'))  # no guessed matching by spelling
    eid, = install(db,a,packet('A',[word('bank')],[]))['created_ids']
    card = db.get_card_by_entry('custom',eid,'concept_recall')
    ctx = db.get_entry('custom',eid).contexts[0]
    assert db.relations.checks_for(ctx.id)[0]['candidate'] == 'shore'
    with db._connect_user(write=True) as c:
        c.execute("INSERT INTO sense_aliases VALUES('en.old','en.bank')")
    install(db,b,packet('B',[word('shore')],[group('old','shore', version=2)],'2'))
    assert members(db.relations) == ['en.bank','en.shore']
    assert not db.relations.groups_for(ref('old'))
    db.delete_book(b)
    assert not members(db.relations) and not db.relations.checks_for(ctx.id)
    assert db.get_card(card.card_id) == card


def test_cross_book_missing_usage_waits_for_matching_definition(db):
    a, b = db.save_book('en','B1'), db.save_book('en','C1')
    eid, = install(db,a,packet('B1',[word('rough')],[]))['created_ids']
    before = db.get_card_by_entry('custom',eid,'concept_recall')
    g = group('brutal','rough')
    missing = dict(ref('rough'),usage_id='add_233')
    g['members'][1]['member_ref'] = missing
    data = packet('C1',[word('brutal')],[g])
    result = install(db,b,data)
    assert result['imported_count'] == 1 and 'rough' in result['warnings'][0]['headword_hint']
    assert not members(db.relations,'brutal') and not members(db.relations,'rough')
    assert db.relations.export_book('C1')[0]['members'][1]['member_ref'] == missing
    assert not db.relations.checks_for(db.get_entry('custom',eid).contexts[0].id)
    assert install(db,b,data)['imported_count'] == 0
    assert db.get_card_by_entry('custom',eid,'concept_recall') == before
    # A relation-only revision supplies no ownership boundary; keep strict checks.
    with pytest.raises(ValueError, match='usage_id'):
        install(db,b,packet('C1',[],[g],'2'))

    # Simulate a later definition update, without reimporting the advanced book.
    entry = db.get_entry('custom',eid).model_dump(exclude={'contexts'})
    extra = entry['extra_fields']
    extra['usages'].append(dict(id='add_233',pos='adj.',gloss_zh='粗暴的'))
    with db.study_transaction() as c:
        db.relations.attach(c)
        catalog._replace_fields(c,entry,{'extra_fields':extra})
        db.relations.refresh(c,['en.rough'])
    assert db.relations.groups_for(missing)[0]['cluster_id'] == 'g'
    assert not members(db.relations,'rough')
    assert db.get_card_by_entry('custom',eid,'concept_recall') == before


def test_same_source_two_installations_and_multiple_sources_per_book(db):
    a,b,c = db.save_book('en','A'), db.save_book('en','B'), db.save_book('en','C')
    p = packet('src',[word('bank'), word('edge')],[group('bank','edge')])
    install(db,a,p)
    install(db,b,p)
    # 1.2.0 enforces one .vbook source per book; cross-source mixing must be rejected.
    with pytest.raises(ValueError,match='不能混装'):
        install(db,b,packet('other',[word('shore')],[group('bank','shore',cid='g2')]))
    install(db,c,packet('other',[word('shore')],[group('bank','shore',cid='g2')]))
    db.delete_book(a)
    assert len(db.relations.groups_for(ref('bank'))) == 2
    install(db,b,packet('src',p[1],[],'2'))
    assert members(db.relations) == ['en.bank','en.shore']
    db.delete_book(b)
    assert not members(db.relations)
    db.delete_book(c)
    assert not members(db.relations)


def test_change_in_network_invalidates_preview_and_bad_usage_rolls_back(db):
    book = db.save_book('en','A')
    words = [word('bank'),word('edge')]
    before = packet('src',words,[group('bank','edge')])
    plan = catalog.preview(db,'','en',book_id=book,decoded=before)
    after = packet('src',words,[group('bank','edge', version=2)])
    with pytest.raises(ValueError, match='重新预览'):
        install(db,book,after,fingerprint=plan['fingerprint'])
    after[2][0]['members'][1]['member_ref']['usage_id'] = 'wrong'
    with pytest.raises(ValueError, match='usage_id'):
        install(db,book,after)
    assert catalog.export_data(db,book)[1] == [] and not members(db.relations)
    assert not db.list_cards()


def test_skipped_and_blocked_senses_cannot_publish_groups(db):
    book = db.save_book('en','A')
    p = packet('src',[word('bank'),word('edge')],[group('bank','edge')])
    fp = catalog.preview(db,'','en',book_id=book,decoded=p)['fingerprint']
    install(db,book,p,selections={'1':[]},fingerprint=fp)
    assert not members(db.relations)
    bad = dict(word('bank'),gloss_zh='另一义项')
    update = packet('src',[bad,word('edge')],p[2])
    assert catalog.preview(db,'','en',book_id=book,decoded=update)['blocked_count'] == 1
    with pytest.raises(ValueError, match='整册更新已停止'):
        install(db,book,update)
    assert not members(db.relations)


def test_revision_member_index_parent_and_user_overlay(tmp_path):
    store = RelationStore(tmp_path/'net.db')
    parent = dict(group('bank','edge',cid='family'),kind='Family',condition='')
    child = dict(group('bank','edge'),family_id='family')
    store.import_book('A','1',[parent,child])
    revised = group('bank','shore')['members']
    revised[0]['profile'] = 'my text'
    store.revise('g', {'members':revised, 'relations':[]})
    assert len(store.groups_for(ref('edge'))) == 1 and len(store.groups_for(ref('shore'))) == 1
    store.import_book('A','2',[parent,dict(group('bank','edge','coast',version=2),family_id='family')])
    g, = store.groups_for(ref('coast'))
    assert {m['profile'] for m in g['members']} == {'my text','shore profile','coast profile'}
    assert g['user_edited'] and g['version'] >= 2


def test_user_edits_clear_fields_and_stale_locks_survive_updates(db):
    book = db.save_book('en','A')
    p = packet('src',[word('bank',ipa='old'),word('edge',ipa='edʒ')],[group('bank','edge')])
    eid = install(db,book,p)['created_ids'][0]
    ctx = db.get_entry('custom',eid).contexts[0]
    old = context_fingerprint(ctx.sentence,ctx.target_form,ctx.usage_id)
    db.relations.put_lock(old,'edge','deny')
    db.add_synonym_whitelist(ctx.id,'shore')
    db.revise_context(ctx.id,{'sentence':'I see an ___.'})
    db.revise_entry(eid,{'ipa':''})
    assert db.relations.entry_is_protected('en.bank')
    assert {r['candidate'] for r in db.relations.pending_locks()} == {'edge','shore'}
    assert 'shore' not in db.get_entry('custom',eid).contexts[0].valid_synonyms
    assert db.relations.checks_for(ctx.id)[0]['verdict'] == 'valid_synonym'
    install(db,book,p)
    entry = db.get_entry('custom',eid)
    assert entry.ipa == '' and any(c.sentence=='I see an ___.' for c in entry.contexts)
    assert len(db.relations.pending_locks()) == 2


def test_course_replacement_invalidates_prior_lock_and_preserves_edited_entry(db):
    book = db.save_book('en','A')
    p = packet('src',[word('bank',ipa='old'),word('edge')],[group('bank','edge')])
    eid = install(db,book,p)['created_ids'][0]
    ctx = db.get_entry('custom',eid).contexts[0]
    db.relations.put_lock(context_fingerprint(ctx.sentence,'bank','u1'),'edge','allow')
    with db._connect_user(write=True) as conn:
        conn.execute("UPDATE custom_entries SET ipa='' WHERE id=?",(eid,))
    install(db,book,packet('src',[word('bank','We see a ___.',ipa='new'),word('edge')],p[2],'2'))
    assert db.relations.pending_locks()[0]['candidate'] == 'edge'
    assert not db.relations.checks_for(ctx.id)
    assert db.get_entry('custom',eid).ipa == '' and db.relations.entry_is_protected('en.bank')


def test_real_http_roundtrip_and_profile_restore(db,tmp_path,monkeypatch):
    from app.audio.manager import AudioManager
    monkeypatch.setattr(AudioManager,'prewarm_words',lambda *args,**kwargs:0)
    book = db.save_book('en','A')
    data = packet('network',[word('bank'),word('edge')],[group('bank','edge')])
    app = create_app(db,session_token='local-only')
    with TestClient(app,headers={'X-Engel-Token':'local-only'}) as client:
        body = dict(default_lang='en',book_id=book,vbook=base64.b64encode(exchange.encode_book(*data)).decode())
        fp = client.post('/api/import/preview',json=body).raise_for_status().json()['fingerprint']
        client.post('/api/import/commit',json=dict(body,fingerprint=fp)).raise_for_status()
        # A source can publish a network-only revision without reissuing any cards.
        update = packet('network',[],[group('bank','edge',version=2)],'2')
        install(db,book,update)
        raw = client.get(f'/api/books/{book}/export?format=vbook').raise_for_status().json()['data']
        meta,entries,groups = exchange.decode_book_full(base64.b64decode(raw))
        assert len(groups)==1 and len(entries)==2 and meta['book_uid']=='network'
        assert meta['version']=='2' and groups[0]['version']==2
        assert install(db,book,(meta,entries,groups))['imported_count']==0
        with archive.export(db) as snapshot:
            other = DatabaseManager(tmp_path/'two'/'seed.db',tmp_path/'two'/'user.db',tmp_path/'empty')
            other.init_all()
            archive.restore(other,snapshot)
            assert members(other.relations) == ['en.bank','en.edge']
            other.delete_book(book)
            assert not members(other.relations)
        assert members(db.relations)
        client.delete(f'/api/books/{book}').raise_for_status()
        assert not members(db.relations)


def test_removal_rejoin_and_deletion_refresh_neighbors(db):
    book = db.save_book('en','A')
    p = packet('src',[word('bank'),word('edge')],[group('bank','edge')])
    bank,edge = install(db,book,p)['created_ids']
    ctx = db.get_entry('custom',bank).contexts[0]
    db.set_membership(book,'custom',edge,False)
    assert not db.relations.checks_for(ctx.id) and not members(db.relations,'edge')
    with pytest.raises(ValueError, match='不接受新增'):
        db.set_membership(book,'custom',edge,True)
    db.set_membership('personal_en','custom',edge,True)
    assert db.relations.checks_for(ctx.id)[0]['candidate']=='edge'
    db.delete_custom_entry(edge)
    assert not db.relations.checks_for(ctx.id) and not members(db.relations,'edge')
    assert db.get_entry('custom',bank).contexts[0].id == ctx.id


def test_stale_version_and_conflicting_second_group_roll_back_both_files(db):
    book = db.save_book('en','A')
    book2 = db.save_book('en','B')
    words = [word('bank'),word('edge')]
    install(db,book,packet('src',words,[group('bank','edge',version=2)],'2'))
    with pytest.raises(ValueError,match='版本倒退'):
        install(db,book,packet('src',words,[],'1'))
    bad = dict(group('bank','shore'),kind='Family',condition='')
    with pytest.raises(ValueError,match='冲突'):
        install(db,book2,packet('other',[word('shore')],[group('bank','shore',cid='new'),bad]))
    assert members(db.relations) == ['en.bank','en.edge']
    assert not db.relations.export_book('other') and not db.find_by_sense_uid('en','en.shore')
    assert db.relations.source_for_book(book)=='src'


def test_homograph_locks_are_sense_specific(db):
    book = db.save_book('en','A')
    words = [word('bank'),dict(word('bank'),sense_uid='en.bank2'),word('edge')]
    groups = [group('bank','edge'),group('bank2','edge',cid='other')]
    ids = install(db,book,packet('src',words,groups))['created_ids']
    contexts = [db.get_entry('custom',eid).contexts[0] for eid in ids[:2]]
    fps = [db.relations.checks_for(ctx.id)[0]['context_fingerprint'] for ctx in contexts]
    assert fps[0]!=fps[1]
    for fp in fps:
        db.relations.put_lock(fp,'edge','deny')
    db.revise_context(contexts[0].id,{'sentence':'We see the ___.'})
    assert [r['context_fingerprint'] for r in db.relations.pending_locks()]==[fps[0]]


def test_explicit_external_word_survives_without_a_card_and_rechecks(db):
    book = db.save_book('en','A')
    g = group('bank')
    outside = dict(lang='en',headword='edge',pos='n.',external_gloss='边缘')
    g['members'].append(dict(member_ref=outside,profile='边缘',ipa='edʒ'))
    eid, = install(db,book,packet('src',[word('bank')],[g]))['created_ids']
    entry = db.get_entry('custom',eid)
    assert db.relations.groups_for(outside,'en') and not db.relation_display_groups(entry)
    assert db.relations.checks_for(entry.contexts[0].id)[0]['verdict']=='miss'
    assert len(db.list_cards())==1
    db.revise_context(entry.contexts[0].id,{'sentence':'I see an ___.'})
    assert db.relations.checks_for(entry.contexts[0].id)[0]['verdict']=='valid_synonym'


def test_legacy_profile_without_network_loads_and_partial_archive_fails(db,tmp_path):
    install(db,db.save_book('en','A'),packet('src',[word('bank')],[]))
    with archive.export(db) as snapshot, ZipFile(snapshot) as source:
        for partial in (False,True):
            stream = io.BytesIO()
            manifest = json.loads(source.read('manifest.json'))
            with ZipFile(stream,'w',ZIP_DEFLATED) as out:
                for name in list(manifest['files']):
                    if name.startswith('relations/') and not (partial and name.endswith('net_books.jsonl')):
                        del manifest['files'][name]
                    else:
                        out.writestr(name,source.read(name))
                out.writestr('manifest.json',json.dumps(manifest))
            root = tmp_path/str(partial)
            other = DatabaseManager(root/'seed.db',root/'user.db',root/'empty')
            other.init_all()
            if partial:
                with pytest.raises(ValueError,match='档案无效'):
                    archive.restore(other,stream)
            else:
                archive.restore(other,stream)
                assert other.find_by_sense_uid('en','en.bank') and not members(other.relations)


def test_formal_retry_observes_revised_member_without_resetting_schedule(db):
    from app.core.session import SessionManager
    book = db.save_book('en','A')
    words = [word('bank','Here is the ___.'),word('edge')]
    bank,edge = install(db,book,packet('src',words,[group('bank','edge')]))['created_ids']
    card = db.get_card_by_entry('custom',bank,'concept_recall')
    sm = SessionManager(db)
    sm.set_card_suspended(db.get_card_by_entry('custom',edge,'concept_recall').card_id,True)
    sm.complete_stage0(card.card_id)
    cue = sm.next_item(lang='en')['cue']
    turn = {k:cue[k] for k in ('card_id','context_id','mode','question_id','submission_id')}
    initial = db.get_card(card.card_id)
    revised = group('bank','edge')['members']
    revised[0]['profile'] = '沿河陆地'
    revised[1]['profile'] = '物体边缘'
    db.relations.revise('g',dict(members=revised))
    result = sm.submit_answer(**turn,user_answers=['edge'])
    assert result['grade']['free_retry'] and not result['committed']
    assert '物体边缘' in result['grade']['feedback_detail']
    assert db.get_card(card.card_id)==initial


def test_member_profile_does_not_resurrect_uninstalled_source(db):
    a,b = db.save_book('en','A'),db.save_book('en','B')
    # The card itself remains installed through A. Only B supplies its edge.
    install(db,a,packet('A',[word('bank'),word('shore'),word('edge')],[group('bank','shore')]))
    p = packet('B',[word('edge')],[group('bank','edge')])
    install(db,b,p)
    g, = db.relations.groups_for(ref('bank'))
    next(m for m in g['members'] if m['headword']=='edge')['profile']='自定义'
    db.relations.revise('g',{'members':g['members']})
    db.delete_book(b)
    assert members(db.relations)==['en.bank','en.shore']
    install(db,db.save_book('en','B'),p)
    assert '自定义' in str(db.relations.groups_for(ref('edge')))
    assert '自定义' not in str(db.relations.export_book('B'))


def test_network_digest_and_portable_field_boundary():
    g = group('bank','edge')
    g['private_token'] = 'private-marker'
    g['members'][0]['member_ref']['entry_id'] = 'private-marker'
    g['members'][1]['morphology'] = {'api_key':'private-marker'}
    p = packet('A',[word('bank'),word('edge')],[g])
    assert 'private-marker' not in str(p) and 'bank profile' in str(p)
    altered = io.BytesIO()
    with ZipFile(io.BytesIO(exchange.encode_book(*p))) as source, ZipFile(altered,'w',ZIP_DEFLATED) as dest:
        manifest = json.loads(source.read('manifest.json'))
        manifest['clusters'][0]['condition']='changed'
        dest.writestr('manifest.json',json.dumps(manifest))
        dest.writestr('entries.jsonl',source.read('entries.jsonl'))
    with pytest.raises(ValueError,match='校验'):
        exchange.decode_book_full(altered.getvalue())


def test_comparison_links_follow_sense_and_hide_out_of_scope_text(db):
    from app.core.session import SessionManager
    a,b = db.save_book('en','A'),db.save_book('en','B')
    bank, = install(db,a,packet('A',[word('bank','I see the ___.',cefr_level='A1')],[]))['created_ids']
    g = group('bank','edge','shore',cid='bank-edge-shore')
    g.update(title='含 shore',condition='shore / edge')
    g['members'][0]['profile']='沿河陆地'
    g['members'][1]['profile']='不等同于 shore'
    g['members'].append({'member_ref':dict(lang='en',headword='coast',pos='n.',external_gloss='海岸')})
    install(db,b,packet('B',[word('edge',cefr_level='A1'),word('shore',cefr_level='B1')],[g]))
    card = db.get_card_by_entry('custom',bank,'concept_recall')
    entry = db.get_entry('custom',bank)
    sm = SessionManager(db)
    preview = sm.get_stage0_card_preview(card.card_id)['cue']['encode_preview']
    groups = preview['relation_groups']
    assert groups and all(w not in str(groups) for w in ('shore','coast','morphology','external_gloss'))
    current,related = groups[0]['members']
    assert current['current'] and not related['current'] and related['headword']=='edge'
    assert not db.relation_display_groups(entry,'u2')
    with TestClient(create_app(db,session_token='probe'),headers={'X-Engel-Token':'probe'}) as client:
        path = f'/api/entries/custom/{bank}/relations'
        assert client.get(path).raise_for_status().json()['groups']==groups
        full = client.get(path, params={'dictionary':True}).raise_for_status().json()['groups']
        assert {m['headword'] for m in full[0]['members']} == {'bank','edge','shore'}
        assert 'coast' not in str(full)
        shore = next(m for m in full[0]['members'] if m['headword']=='shore')
        reverse = f"/api/entries/custom/{shore['entry_id']}/relations?dictionary=true"
        assert 'bank' in client.get(reverse).raise_for_status().text
        params = {'lang':'en','sense_uid':related['member_ref']['sense_uid']}
        item, = client.get('/api/entries',params=params).raise_for_status().json()['items']
        assert item['entry']['id']==related['entry_id']
        db.save_book('en','B',b,True,'B1')
        assert not client.get(path).json()['groups']
        assert not client.get('/api/entries',params=params).json()['items']
        db.save_book('en','B',b,True,'A1')
        assert client.get(path).json()['groups']==groups
        assert client.get(path, params={'dictionary':True}).json()['groups'] == groups
    ctx = entry.contexts[0]
    retry = sm.submit_answer(card.card_id,ctx.id,'cloze',['edge'])
    assert retry['reveal_info'] is None and 'relation_groups' not in str(retry)
    assert 'shore' not in retry['grade']['feedback_detail']
    reveal = sm.submit_answer(card.card_id,ctx.id,'cloze',['bank'])
    assert reveal['reveal_info']['relation_groups']==groups


def test_network_only_update_and_scope_are_immediate(db):
    a,b = db.save_book('en','A'),db.save_book('en','B')
    bank, = install(db,a,packet('A',[word('bank',cefr_level='A1')],[]))['created_ids']
    install(db,b,packet('B',[word('edge',cefr_level='A1'),word('shore',cefr_level='C1')],[]))
    install(db,b,packet('B',[],[group('bank','edge','shore')],'2'))
    entry = db.get_entry('custom',bank)
    visible, = db.relation_display_groups(entry)
    assert [m['headword'] for m in visible['members']]==['bank','edge']
    db.save_book('en','B',b,False)
    assert not db.relation_display_groups(entry)
    db.save_book('en','B',b,True)
    assert db.relation_display_groups(entry)
    install(db,b,packet('B',[],[],'3'))
    assert not members(db.relations) and not db.relations.checks_for(entry.contexts[0].id)




def test_cross_book_candidates_do_not_leak_via_old_notes(db):
    from app.core.practice import PracticeAction,Question
    from app.core.usages import for_context
    a,b = db.save_book('en','A'), db.save_book('en','B')
    g = group('bank','edge')
    for m,w in zip(g['members'],('bank','edge')):
        m.update(headword=w,pos='n.',profile='河边')
    bank = word('bank','I see the ___.',cefr_level='A1',sense_synonyms={'edge':'河岸'})
    eid, = install(db,a,packet('A',[bank],[g]))['created_ids']
    install(db,b,packet('B',[word('edge',cefr_level='B1')],[g]))
    entry = db.get_entry('custom',eid)
    x = entry.contexts[0]
    for action in (lambda:db.save_book('en','B',b,False),lambda:db.delete_book(b),db.init_all,db.init_all):
        action()
        assert 'edge' not in str(db.display_notes(entry))
        assert db.relations.checks_for(x.id)[0]['candidate']=='edge'
        q = Question(for_context(entry,x),x,'zh')
        assert q.evaluate(PracticeAction(action='answer',answers=['edge'],index=0,round_id='x'),db.get_settings(),db=db)['retry']
    assert not db.relations.groups_for(ref('edge'))
    with db.relations._connect() as c:
        c.execute('DELETE FROM net_checks')
    db.init_all()
    assert db.relations.checks_for(x.id)


def test_explicit_upgrade_rejects_shared_and_changed_definitions(db):
    a,b = db.save_book('en','A'),db.save_book('en','B')
    old = packet('A',[word('bank')],[])
    item = word('bank')
    item['extra_fields']['usages'][0]['cue_tag']='美式'
    newer = packet('A',[item],[],'2')
    eid, = install(db,a,old)['created_ids']
    assert catalog.preview(db,'','en',book_id=a,decoded=newer)['blocked_count']==1
    with pytest.raises(ValueError, match='整册更新已停止'):
        install(db,a,newer)
    db.set_membership(b,'custom',eid,True)
    with pytest.raises(ValueError,match='不允许覆盖'):
        install(db,a,newer,previous=old)
    db.set_membership(b,'custom',eid,False)
    assert not install(db,a,newer,previous=old)['blocked_count']
    assert db.get_entry('custom',eid).extra_fields['usages'][0]['cue_tag']=='美式'
    db.revise_entry(eid,{'gloss_zh':'个人释义'})
    with pytest.raises(ValueError,match='不允许覆盖'):
        install(db,a,packet('A',[word('bank')],[],'3'),previous=newer)


def test_upgrade_cannot_retire_an_open_turn(db):
    from app.core.training import new_turn,save_turn
    book = db.save_book('en','A')
    item = word('bank')
    item['contexts'].append(dict(item['contexts'][0],sentence='Look at the ___.'))
    first = packet('A',[item],[])
    eid, = install(db,book,first)['created_ids']
    card = db.get_card_by_entry('custom',eid,'concept_recall')
    ctx = next(x for x in db.get_entry('custom',eid).contexts if x.sentence.startswith('I see'))
    turn = new_turn(card.card_id,ctx.id,'cloze')
    with db._connect_user(write=True) as c:
        save_turn(c,turn)
    item['contexts'][1]['sentence']='We passed the ___.'
    second = packet('A',[item],[],'2')
    assert install(db,book,second,previous=first)['retired_examples']==1
    item['contexts'][0]['sentence']='I walked to the ___.'
    with pytest.raises(ValueError,match='正在作答'):
        install(db,book,packet('A',[item],[],'3'),previous=second)
    assert ctx in db.get_entry('custom',eid).contexts




def _forbid_full_rebuild(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError('unexpected full projection scan or rebuild')

    monkeypatch.setattr(RelationStore, '_projection_digest', staticmethod(boom))
    monkeypatch.setattr(RelationStore, '_materialize', boom)


def _assert_init_skips_rebuild(db, monkeypatch):
    with monkeypatch.context() as m:
        _forbid_full_rebuild(m)
        db.init_all()


def test_clean_reopen_and_scope_changes_skip_full_rebuild(db, monkeypatch):
    from app.core.session import SessionManager
    a, b = db.save_book('en', 'A'), db.save_book('en', 'B')
    bank, = install(db, a, packet('A', [word('bank', 'I see the ___.')], []))['created_ids']
    edge, = install(db, b, packet('B', [word('edge')], [group('bank', 'edge')]))['created_ids']
    db.init_all()

    _assert_init_skips_rebuild(db, monkeypatch)

    # Normal study review and enabled/level toggles must keep projection clean.
    card = db.get_card_by_entry('custom', bank, 'concept_recall')
    sm = SessionManager(db)
    sm.set_card_suspended(db.get_card_by_entry('custom', edge, 'concept_recall').card_id, True)
    sm.complete_stage0(card.card_id)
    cue = sm.next_item(lang='en')['cue']
    sm.submit_answer(card.card_id, cue['context_id'], cue['mode'], ['bank'])
    db.update_book_scope('en', {b: False})
    db.save_book('en', 'B', b, True, 'A2')
    _assert_init_skips_rebuild(db, monkeypatch)


def test_incremental_mutators_preserve_clean_projection(db, monkeypatch):
    a, b = db.save_book('en', 'A'), db.save_book('en', 'B')
    bank, = install(db, a, packet('A', [word('bank', 'I see the ___.')], []))['created_ids']
    edge, = install(db, b, packet('B', [word('edge')], [group('bank', 'edge')]))['created_ids']
    db.init_all()

    _assert_init_skips_rebuild(db, monkeypatch)

    # create_custom_entry
    with pytest.raises(ValueError, match='不接受新增'):
        db.create_custom_entry(word('shore', 'Walk on the ___.'), book_id=a)
    extra, _ = db.create_custom_entry(word('shore', 'Walk on the ___.'), book_id='personal_en')
    _assert_init_skips_rebuild(db, monkeypatch)

    # add_extra_context
    ctx = db.add_extra_context('custom', bank, dict(sentence='Look at the ___.', target_form='bank', usage_id='u1'))
    _assert_init_skips_rebuild(db, monkeypatch)
    assert any(r['candidate'] == 'edge' for r in db.relations.checks_for(ctx.id))

    # revise_entry & revise_context
    db.revise_entry(bank, {'ipa': 'bæŋk'})
    db.revise_context(ctx.id, {'sentence': 'Stare at the ___.'})
    _assert_init_skips_rebuild(db, monkeypatch)
    assert any(r['candidate'] == 'edge' for r in db.relations.checks_for(ctx.id))

    # relations.revise
    revised = group('bank', 'edge')['members']
    revised[0]['profile'] = 'updated profile'
    db.relations.revise('g', {'members': revised})
    _assert_init_skips_rebuild(db, monkeypatch)
    assert any(m['profile'] == 'updated profile' for m in db.relations.groups_for(ref('bank'))[0]['members'])

    # set_membership
    with pytest.raises(ValueError, match='不接受新增'):
        db.set_membership(a, 'custom', edge, True)
    db.set_membership('personal_en', 'custom', edge, True)
    db.set_membership('personal_en', 'custom', edge, False)
    _assert_init_skips_rebuild(db, monkeypatch)

    # delete_custom_entry
    assert db.delete_custom_entry(extra.id)
    _assert_init_skips_rebuild(db, monkeypatch)

    # delete_book
    db.delete_book(b)
    _assert_init_skips_rebuild(db, monkeypatch)
    assert not members(db.relations)
    assert not db.relations.checks_for(ctx.id)


def test_raw_sql_mutation_forces_rebuild_even_after_incremental_op(db):
    a, b = db.save_book('en', 'A'), db.save_book('en', 'B')
    bank, = install(db, a, packet('A', [word('bank', 'I see the ___.')], []))['created_ids']
    edge, = install(db, b, packet('B', [word('edge')], [group('bank', 'edge')]))['created_ids']
    db.init_all()
    ctx = db.get_entry('custom', bank).contexts[0]

    # Raw write in relations DB triggers rebuild and restores net_checks.
    with db.relations._connect() as c:
        c.execute('DELETE FROM net_checks')
    db.init_all()
    assert db.relations.checks_for(ctx.id)

    # Raw write in user DB sets dirty=1; subsequent incremental edit must NOT clear it.
    with db._connect_user(write=True) as c:
        c.execute("UPDATE custom_entries SET ipa='raw-ipa' WHERE id=?", (edge,))
    db.revise_entry(bank, {'ipa': 'bæŋk'})
    with db._connect_user() as c:
        assert c.execute('SELECT dirty FROM projection_user_state WHERE id=1').fetchone()[0] == 1
    db.init_all()
    rebuilt_edge = next(m for m in db.relations.groups_for(ref('bank'))[0]['members'] if m['headword'] == 'edge')
    assert rebuilt_edge['ipa'] == 'raw-ipa'


def test_token_salt_and_seed_mismatch_trigger_rebuild(db, monkeypatch):
    a, b = db.save_book('en', 'A'), db.save_book('en', 'B')
    install(db, a, packet('A', [word('bank', 'I see the ___.')], []))
    install(db, b, packet('B', [word('edge')], [group('bank', 'edge')]))
    db.init_all()

    calls = []
    orig = RelationStore._materialize

    def spy(self, *args, **kwargs):
        calls.append(args[1])
        return orig(self, *args, **kwargs)

    monkeypatch.setattr(RelationStore, '_materialize', spy)

    # Token mismatch
    with db._connect_user(write=True) as c:
        c.execute("UPDATE projection_user_state SET token='stale-token' WHERE id=1")
    db.init_all()
    assert calls
    calls.clear()

    # Salt mismatch
    with db.relations._connect() as c:
        c.execute("UPDATE projection_state SET salt='projection-old' WHERE id=1")
    db.init_all()
    assert calls
    calls.clear()

    # Seed DB change
    with db.relations._connect() as c:
        c.execute("UPDATE projection_state SET seed_digest='old-seed-digest' WHERE id=1")
    db.init_all()
    assert calls


def test_legacy_projection_cache_migrates_once_without_rematerializing(db, monkeypatch):
    a, b = db.save_book('en', 'A'), db.save_book('en', 'B')
    install(db, a, packet('A', [word('bank', 'I see the ___.')], []))
    install(db, b, packet('B', [word('edge')], [group('bank', 'edge')]))
    db.init_all()

    # Simulate legacy profile: projection_cache populated, projection_state uninitialized.
    with db._connect_user(write=True) as c:
        db.relations.attach(c)
        digest = RelationStore._projection_digest(c)
        c.execute('INSERT OR REPLACE INTO network.projection_cache VALUES (1, ?)', (digest,))
        c.execute("UPDATE network.projection_state SET dirty=1, token='', salt='', seed_digest='' WHERE id=1")
        c.execute("UPDATE main.projection_user_state SET dirty=1, token='' WHERE id=1")

    def no_materialize(*args, **kwargs):
        raise AssertionError('legacy matching cache must not rematerialize')

    monkeypatch.setattr(RelationStore, '_materialize', no_materialize)
    db.init_all()

    with db.relations._connect() as c:
        assert c.execute('SELECT 1 FROM projection_cache WHERE id=1').fetchone() is None
        row = c.execute('SELECT dirty, token, salt FROM projection_state WHERE id=1').fetchone()
        assert row['dirty'] == 0 and row['token'] and row['salt']

    _forbid_full_rebuild(monkeypatch)
    db.init_all()


def test_profile_restore_rebuilds_once_then_skips(db, tmp_path, monkeypatch):
    a, b = db.save_book('en', 'A'), db.save_book('en', 'B')
    install(db, a, packet('A', [word('bank', 'I see the ___.')], []))
    install(db, b, packet('B', [word('edge')], [group('bank', 'edge')]))
    with archive.export(db) as snapshot:
        other = DatabaseManager(tmp_path / 'r' / 'seed.db', tmp_path / 'r' / 'user.db', tmp_path / 'empty')
        other.init_all()
        archive.restore(other, snapshot)
        assert members(other.relations) == ['en.bank', 'en.edge']

        _forbid_full_rebuild(monkeypatch)
        other.init_all()
