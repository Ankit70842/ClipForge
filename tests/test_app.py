import json
import time
from pathlib import Path
from uuid import uuid4
import pytest
from app import config,db,service,media,publishing,worker
from app.models import Campaign,ClipEdit,SourceImport

@pytest.fixture(autouse=True)
def isolated(tmp_path,monkeypatch):
    monkeypatch.setattr(config,'HOME',tmp_path)
    monkeypatch.setattr(config,'DATA',tmp_path/'data')
    monkeypatch.setattr(config,'MEDIA',tmp_path/'media')
    monkeypatch.setattr(config,'DB',tmp_path/'data/clips.db')
    db.init()

def account(platform='youtube',tested=True):
    aid=str(uuid4())
    with db.connect() as c:c.execute('INSERT INTO accounts VALUES(?,?,?,?,?,?,?)',(aid,platform,'target-'+aid,'Test account','secret',json.dumps({'private_test':tested,'identity_verified':True}),time.time()))
    return aid

def campaign(aid=None):
    row=service.save_campaign(Campaign(name='Authorized campaign',deadline=time.time()+7*86400,rights_evidence='Creator-provided licensed campaign source.',accepted=True,account_ids=[aid or account()]))
    return service.approve(row['id'])

def clip(crow):
    sid=str(uuid4());cid=str(uuid4());path=config.MEDIA/(cid+'.mp4');path.write_bytes(('original-video-'+cid).encode())
    with db.connect() as c:
        c.execute('INSERT INTO sources(id,campaign_id,name,path,hash,status,data,created) VALUES(?,?,?,?,?,?,?,?)',(sid,crow['id'],'source',str(path),service.file_hash(path),'ready',json.dumps({'duration':100}),time.time()))
        c.execute('INSERT INTO clips VALUES(?,?,?,?,?,?,?,?,?,?,?)',(cid,crow['id'],sid,crow['revision'],0,30,'ready',json.dumps({'title':'A real moment.','quality':{'full_decode':True}}),str(path),service.file_hash(path),time.time()))
    return db.get('clips',cid)

def test_campaign_requires_actual_acceptance():
    row=service.save_campaign(Campaign(name='Unconfirmed'))
    with pytest.raises(ValueError,match='acceptance'):service.approve(row['id'])

def test_revision_invalidates_approval_and_pending_posts():
    c=campaign();v=clip(c);service.schedule(v['id'])
    changed=service.save_campaign(Campaign.model_validate(c['data']).model_copy(update={'attribution':'New requirements'}),c['id'])
    assert changed['revision']==2 and changed['approved_revision'] is None
    assert db.rows('publications')[0]['status']=='blocked'
    with pytest.raises(ValueError):service.campaign_guard(c['id'])

def test_stale_terms_stop_work():
    c=campaign();data=c['data']|{'terms_checked':time.time()-86401}
    with db.connect() as conn:conn.execute('UPDATE campaigns SET data=? WHERE id=?',(json.dumps(data),c['id']))
    with pytest.raises(ValueError,match='Reconfirm'):service.campaign_guard(c['id'])

def test_rights_and_platform_guard():
    c=campaign();service.campaign_guard(c['id'],c['revision'],'youtube')
    with db.connect() as conn:conn.execute("UPDATE campaigns SET status='paused' WHERE id=?",(c['id'],))
    with pytest.raises(ValueError):service.campaign_guard(c['id'])

def test_selection_distinct_complete_context():
    segments=[{'start':i*10,'end':i*10+9,'text':f'Because this is a complete moment {i}.','words':[{'start':i*10,'end':i*10+9,'word':'moment','probability':.95}]} for i in range(12)]
    picks=media.choose_highlights(segments,20,35,3)
    assert len(picks)==3
    assert all(20<=p['end']-p['start']<=35 and not p['uncertain'] for p in picks)
    assert all(a['end']<=b['start'] or b['end']<=a['start'] for i,a in enumerate(picks) for b in picks[i+1:])

def test_incomplete_or_unconfident_selection_needs_review():
    picks=media.choose_highlights([{'start':0,'end':25,'text':'this ends midway and','words':[]}])
    assert picks[0]['uncertain']


def test_inbox_waits_for_completed_files_and_imports_once(tmp_path):
    from app import inbox
    c=campaign();folder=tmp_path/'incoming'
    inbox.configure(c['id'],folder,'Creator-provided campaign footage')
    (folder/'source.mp4').write_bytes(b'first block')
    (folder/'unfinished.mp4.part').write_bytes(b'incomplete')
    inbox.scan()
    assert db.rows('sources')==[]
    with db.connect() as conn:
        key='inbox:'+c['id'];item=json.loads(conn.execute('SELECT value FROM settings WHERE key=?',(key,)).fetchone()[0])
        item['files']['source.mp4']['stable_since']=time.time()-40
        conn.execute('UPDATE settings SET value=? WHERE key=?',(json.dumps(item),key))
    inbox.scan();inbox.scan()
    assert len(db.rows('sources'))==1 and len(db.rows('jobs'))==1


def test_highlights_with_numpy_timestamps_can_be_saved():
    import numpy as np
    segments=[{'start':np.float64(0),'end':np.float64(25),'text':'A complete thought.','words':[{'probability':np.float64(.95)}]}]
    picks=media.choose_highlights(segments)
    assert json.loads(json.dumps(picks))[0]['uncertain'] is False

def test_captions_clip_and_escape(tmp_path):
    cues=media.captions([{'start':8,'end':14,'text':'bad {tag} \\ text'}],10,13,tmp_path)
    assert cues[0]['start']==0 and cues[0]['end']==3
    text=(tmp_path/'captions.ass').read_text()
    assert '{tag}' not in text and '\\ text' not in text

def test_caption_corrections_preserve_timing(tmp_path):
    segments=[{'start':0,'end':2,'words':[{'start':0,'end':1,'word':'hello'},{'start':1,'end':2,'word':'world'}]}]
    assert media.captions(segments,0,2,tmp_path,override='Hello there')[0]['text']=='Hello there'
    with pytest.raises(ValueError):media.captions(segments,0,2,tmp_path,override='too many new words')

def test_schedule_idempotency_and_private_test_transition():
    c=campaign();v=clip(c);service.schedule(v['id']);service.schedule(v['id'])
    assert len(db.rows('publications'))==1
    service.schedule(v['id'],private=True)
    p=db.rows('publications')[0]
    assert p['data']['private'] is True and p['due']<time.time()+1
    publishing.complete(p,'video123','https://www.youtube.com/watch?v=video123')
    assert db.get('publications',p['id'])['status']=='private_uploaded'
    assert not db.rows('submissions')
    assert db.get('accounts',p['account_id'])['data']['private_test']
    service.schedule(v['id'])
    p=db.get('publications',p['id'])
    assert not p['data']['private'] and p['status']=='queued'

def test_post_schedule_daily_limit_across_campaigns():
    aid=account();c=campaign(aid)
    for _ in range(3):service.schedule(clip(c)['id'])
    pubs=db.rows('publications');days=[__import__('datetime').datetime.fromtimestamp(p['due'],service.IST).date() for p in pubs]
    assert max(days.count(day) for day in days)<=2

def test_changed_output_cannot_be_scheduled():
    c=campaign();v=clip(c);Path(v['path']).write_bytes(b'tampered')
    with pytest.raises(ValueError,match='changed'):service.schedule(v['id'])

def test_recovery_does_not_repeat_uncertain_writes():
    c=campaign();v=clip(c);service.schedule(v['id']);p=db.rows('publications')[0]
    with db.connect() as conn:conn.execute("UPDATE publications SET status='sending' WHERE id=?",(p['id'],))
    worker.recover()
    assert db.get('publications',p['id'])['status']=='uncertain'

def test_resumable_write_recovery_can_probe():
    c=campaign();v=clip(c);service.schedule(v['id']);p=db.rows('publications')[0]
    publishing.update(p['id'],'sending',phase='upload',session_ref='protected-session')
    worker.recover()
    assert db.get('publications',p['id'])['status']=='processing'

def test_public_post_creates_submission_only_once():
    c=campaign();v=clip(c);service.schedule(v['id']);p=db.rows('publications')[0]
    publishing.complete(p,'post1','https://www.youtube.com/watch?v=post1')
    publishing.complete(p,'post1','https://www.youtube.com/watch?v=post1')
    assert len(db.rows('submissions'))==1
    assert db.rows('submissions')[0]['deadline']<=time.time()+1801

def test_youtube_resumable_chunk_probe_and_confirm(monkeypatch):
    c=campaign();v=clip(c);service.schedule(v['id']);p=db.rows('publications')[0]
    class Secrets:
        def write(self,v):return 'session'
        def read(self,v):return 'https://www.googleapis.com/upload/session'
    monkeypatch.setattr(publishing,'store',lambda:Secrets())
    monkeypatch.setattr(publishing,'credentials',lambda a:'test-token')
    calls=[]
    def request(method,url,token=None,**kw):
        calls.append((method,url,kw))
        if 'uploadType' in kw.get('params',{}):return 200,{'location':'https://www.googleapis.com/upload/session'},{}
        if kw.get('headers',{}).get('Content-Range','').startswith('bytes */'):return 308,{},{}
        if kw.get('headers',{}).get('Content-Range'):return 200,{}, {'id':'video123'}
        if method=='PUT':return 200,{},{}
        return 200,{}, {'items':[{'status':{'privacyStatus':'public'}}]}
    monkeypatch.setattr(publishing,'request',request)
    for _ in range(3):publishing.step(p['id'])
    assert db.get('publications',p['id'])['status']=='published'
    assert any(call[2].get('headers',{}).get('Content-Range','').startswith('bytes */') for call in calls)

def test_youtube_public_upload_requires_private_test(monkeypatch):
    c=campaign(account(tested=False));v=clip(c);service.schedule(v['id']);p=db.rows('publications')[0]
    monkeypatch.setattr(publishing,'credentials',lambda a:'test')
    with pytest.raises(ValueError,match='private YouTube'):publishing.step(p['id'])

def test_clip_edit_blocked_after_posting():
    c=campaign();v=clip(c);service.schedule(v['id'])
    with pytest.raises(ValueError,match='Cancel'):service.edit_clip(v['id'],ClipEdit(start=0,end=30,title='Edited'))



def test_download_rejects_private_destinations(monkeypatch):
    from app.network import public_url
    monkeypatch.setattr('socket.getaddrinfo',lambda *a,**kw:[(2,1,6,'',('127.0.0.1',443))])
    with pytest.raises(ValueError,match='Private'):public_url('https://evil.example/video.mp4')
    with pytest.raises(ValueError):public_url('http://example.com/video.mp4')
    with pytest.raises(ValueError):public_url('https://example.com/video.mp4',['other.example'])

def test_failed_job_records_truthful_status(monkeypatch):
    c=campaign();sid=str(uuid4())
    with db.connect() as conn:conn.execute('INSERT INTO sources(id,campaign_id,name,status,data,created) VALUES(?,?,?,?,?,?)',(sid,c['id'],'missing','queued','{}',time.time()))
    db.enqueue('ingest',sid)
    monkeypatch.setattr(worker,'ingest',lambda *a:(_ for _ in ()).throw(ValueError('Unreadable source')))
    assert worker.tick()
    assert db.rows('jobs')[0]['status']=='failed'
    assert db.get('sources',sid)['status']=='needs_attention'

def test_worker_pause_keeps_job_queued():
    db.enqueue('discover','directories')
    with db.connect() as c:c.execute("UPDATE settings SET value='true' WHERE key='paused'")
    assert not worker.tick()
    assert db.rows('jobs')[0]['status']=='queued'

def test_private_test_requires_youtube_account():
    c=campaign(account(platform='instagram'));v=clip(c)
    with pytest.raises(ValueError,match='no YouTube'):service.schedule(v['id'],private=True)

def test_instagram_durable_phases_and_independent_outcome(monkeypatch):
    aid=account('instagram');c=campaign(aid);v=clip(c);service.schedule(v['id']);pub=db.rows('publications')[0]
    class Secrets:
        def write(self,v):return 'ig-session'
        def read(self,v):return 'https://rupload.facebook.com/ig-api-upload/v27.0/container1'
    monkeypatch.setattr(publishing,'store',lambda:Secrets())
    monkeypatch.setattr(publishing,'credentials',lambda a:'test-token')
    writes=[]
    def request(method,url,token=None,**kwargs):
        if method=='POST':writes.append(url)
        if url.endswith('/content_publishing_limit'):return 200,{}, {'data':[{'quota_usage':0,'config':{'quota_total':100}}]}
        if url.endswith('/media'):return 200,{}, {'id':'container1'}
        if 'rupload' in url:return 200,{}, {'success':True}
        if url.endswith('/container1'):return 200,{}, {'status_code':'FINISHED'}
        if url.endswith('/media_publish'):return 200,{}, {'id':'post1'}
        return 200,{}, {'id':'post1','permalink':'https://www.instagram.com/reel/test/'}
    monkeypatch.setattr(publishing,'request',request)
    for _ in range(4):publishing.step(pub['id'])
    assert db.get('publications',pub['id'])['status']=='published'
    assert len(writes)==3 and len(db.rows('submissions'))==1

def test_cli_status_and_campaign_import(capsys,tmp_path):
    import clips
    assert clips.main(['status','--json'])==0
    assert json.loads(capsys.readouterr().out)['accounts']==[]
    config_file=tmp_path/'campaign.json';config_file.write_text(json.dumps({'name':'Headless campaign'}))
    assert clips.main(['campaign',str(config_file)])==0
    assert json.loads(capsys.readouterr().out)['status']=='draft'

def test_actual_daily_limit_prevents_overdue_backlog_posts():
    aid=account();c=campaign(aid)
    for index in range(2):
        v=clip(c);service.schedule(v['id']);p=next(p for p in db.rows('publications') if p['clip_id']==v['id'])
        publishing.complete(p,'post'+str(index),'https://www.youtube.com/watch?v=post'+str(index))
    v=clip(c);service.schedule(v['id']);p=next(p for p in db.rows('publications') if p['clip_id']==v['id'])
    with pytest.raises(ValueError,match='Actual daily'):publishing.guard(p,db.get('accounts',aid))

def test_instagram_import_discovers_exact_page_and_checks_username(monkeypatch):
    page={'id':'12345','name':'ClipRally','tasks':['CREATE_CONTENT'],'access_token':'test-page-credential','instagram_business_account':{'id':'98765'}}
    def request(method,url,token=None,**kwargs):
        if url.endswith('/me/accounts'):return 200,{}, {'data':[page]}
        if url.endswith('/content_publishing_limit'):return 200,{}, {'data':[{'quota_usage':0}]}
        return 200,{}, {'id':'98765','username':'cliprally._'}
    monkeypatch.setattr(publishing,'request',request)
    monkeypatch.setattr(publishing,'save_account',lambda platform,target,name,credentials,data:{'target':target,'data':data})
    body={'access_token':'test-user-credential','expected_username':'cliprally._','expected_page_name':'ClipRally','expires_at':time.time()+3600}
    result=publishing.instagram_connect(body)
    assert result['target']=='98765' and result['data']['page_id']=='12345'
    with pytest.raises(ValueError,match='username'):publishing.instagram_connect(body|{'expected_username':'another_account'})

def test_instagram_import_rejects_ambiguous_page_names(monkeypatch):
    pages=[{'id':str(i),'name':'ClipRally','tasks':['CREATE_CONTENT'],'access_token':'test','instagram_business_account':{'id':'98765'}} for i in (1,2)]
    monkeypatch.setattr(publishing,'request',lambda *a,**kw:(200,{}, {'data':pages}))
    with pytest.raises(ValueError,match='Selected Page'):
        publishing.instagram_connect({'access_token':'test-user-credential','expected_username':'cliprally._','expected_page_name':'ClipRally','expires_at':time.time()+3600})
