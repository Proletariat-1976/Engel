"""Drive two independent installations through the same routes as the desktop page."""
import io
import json
import re
from zipfile import ZipFile,ZIP_DEFLATED

from fastapi.testclient import TestClient

from app.api.server import create_app
from app.core.catalog import extensions
from app.core.database import DatabaseManager
from app.core.models import AppSettings
from app.core.session import SessionManager


def installation(folder):
    db=DatabaseManager(folder/'lex'/'seed.db',folder/'user'/'user.db',folder/'seeds')
    app=create_app(db,session_token='local-only')
    return TestClient(app,headers={'X-Engel-Token':'local-only'})


def activate(c,key):
    c.post(f'/api/profiles/{key}/activate').raise_for_status()
    assert c.get('/api/settings').status_code==403
    c.headers['X-Engel-Token']=re.search('name="engel-token" content="([^"]+)"',c.get('/').text)[1]
    assert c.get('/api/profiles').json()['current']==key


def seed(root,word):
    folder=root/'seeds';folder.mkdir(parents=True,exist_ok=True)
    (folder/'vocab.json').write_text(json.dumps([dict(lang='en',id=word,headword=word,
        gloss_zh='测试',contexts=[dict(id=word+'-1',sentence='Our ___.',target_form=word)])]),encoding='utf8')


def test_isolation_reopen_and_seed_upgrade(tmp_path):
    seed(tmp_path,'garden')
    with installation(tmp_path) as c:
        db=c.app.state.db
        db.save_settings(AppSettings(theme='night'))
        cid=db.list_cards()[0].card_id
        c.app.state.sessions.submit_answer(cid,'garden-1','cloze',['garden'])
        db.save_book('en','实验记录')
        seed(tmp_path,'market')
        target=c.post('/api/profiles',json={'name':'长期'}).raise_for_status().json()['id']
        assert c.post('/api/profiles',json={'name':' 长期 '}).status_code==400
        assert c.post('/api/profiles/unknown/activate').status_code==400
        activate(c,target)
        assert c.get('/api/settings').json()['theme']=='paper'
        backup=c.get('/api/backup/export').json()
        assert not backup['review_logs'] and [x['entry_id'] for x in backup['cards']]==['market']
        assert '实验记录' not in str(backup['books'])
        c.post('/api/books',json=dict(lang='en',title='私人书架')).raise_for_status()
    with installation(tmp_path) as c:
        assert c.get('/api/profiles').json()['current']==target
        assert '私人书架' in c.get('/api/backup/export').text
        activate(c,'experiment')
        assert c.get('/api/settings').json()['theme']=='night'
        assert db.get_entry('seed','garden') and db.get_card(cid).reps==1
        assert '私人书架' not in c.get('/api/backup/export').text


def test_cross_directory_recovery_and_corruption(tmp_path):
    src,dst=tmp_path/'一',tmp_path/'二'
    seed(src,'garden');seed(dst,'market')
    with installation(src) as c:
        db=c.app.state.db
        db.save_settings(AppSettings(theme='night',muted=True))
        # A legacy setting still on disk must not be carried into the new profile.
        with db._connect_user(write=True) as conn:
            conn.execute('INSERT OR REPLACE INTO settings VALUES (?,?)', ('proxy_url', json.dumps('not-portable')))
        extensions(db).install('{"headword":"test","gloss_zh":"测试"}','en','词典','1','CC0')
        sm=c.app.state.sessions
        cid=db.list_cards()[0].card_id
        sm.complete_stage0(cid)
        cue=sm.next_item(lang='en')['cue']
        data={k:cue[k] for k in ['card_id','question_id','submission_id','context_id','mode']}
        r=sm.submit_answer(**data,user_answers=['garden'])
        _,other=db.create_custom_entry(dict(lang='en',headword='river',gloss_zh='河流'))
        sm.complete_stage0(other.card_id)
        cue=sm.next_item(lang='en')['cue']
        sm.mark_aid(other.card_id,cue['question_id'],'paste')
        snapshot=db.export_user_backup()
        raw=c.get('/api/profiles/backup').raise_for_status().content
        with ZipFile(io.BytesIO(raw)) as z:
            assert b'not-portable' not in z.read('user/settings.jsonl')
            broken=io.BytesIO()
            with ZipFile(broken,'w',ZIP_DEFLATED) as altered:
                for name in z.namelist():
                    altered.writestr(name,z.read(name)+(b' ' if name=='user/cards.jsonl' else b''))
    with installation(dst) as c:
        url='/api/profiles/restore'
        params={'name':'迁移测试'}
        for bad in (raw[:100], b'{}',broken.getvalue()):
            assert c.post(url,params=params,content=bad).status_code==400
            assert len(c.get('/api/profiles').json()['items'])==1
        key=c.post(url,params=params,content=raw).raise_for_status().json()['id']
        assert c.get('/api/profiles').json()['current']=='experiment'
        assert not c.get('/api/backup/export').json()['review_logs']
        activate(c,key)
        target=c.app.state.profiles.database(key)
        assert target.get_settings().theme=='night'
        with target._connect_user() as conn:
            assert not conn.execute("SELECT 1 FROM settings WHERE key='proxy_url'").fetchone()
        assert target.get_settings().muted
        assert extensions(target).list_packs('en')[0]['name']=='词典'
        after=target.export_user_backup()
        for name in ('review_logs','recall_evidence','study_events','study_turns','study_runtime','study_receipts','custom_entries'):
            assert after[name]==snapshot[name], name
        assert target.get_entry('seed','garden') and target.get_entry('seed','market')
        assert SessionManager(target).submit_answer(**data,user_answers=['garden'])==r
        assert target.get_card(cid).reps==1
        resumed=c.get('/api/session/next?lang=en').json()['cue']
        assert resumed['question_id']==cue['question_id'] and resumed['aids']==['paste']
        assert c.post(url,params=params,content=raw).status_code==400
        assert len(c.get('/api/profiles').json()['items'])==2
