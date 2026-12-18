import json
import threading
import time
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import pytest
from app import config, db, submission_bridge as bridge


@pytest.fixture
def queue(tmp_path, monkeypatch):
    monkeypatch.setattr(config,'DATA',tmp_path/'data')
    monkeypatch.setattr(config,'MEDIA',tmp_path/'media')
    monkeypatch.setattr(config,'DB',tmp_path/'data'/'clips.db')
    db.init()
    now=time.time()
    campaign={'url':'https://contentrewards.com/c/campaigns/565184e8-b802-4b36-8508-dd9b82949e23','terms_checked':now,'deadline':now+3600}
    with db.connect() as c:
        c.execute('INSERT INTO campaigns VALUES(?,?,?,?,?,?)',('campaign',1,'active',json.dumps(campaign),1,now))
        c.execute('INSERT INTO accounts VALUES(?,?,?,?,?,?,?)',('account','youtube','target','ClipRally','secret','{}',now))
        c.execute('INSERT INTO sources(id,campaign_id,name,status,created) VALUES(?,?,?,?,?)',('source','campaign','Footage','ready',now))
        c.execute('INSERT INTO clips VALUES(?,?,?,?,?,?,?,?,?,?,?)',('clip','campaign','source',1,0,20,'ready','{}',None,None,now))
        c.execute('INSERT INTO publications VALUES(?,?,?,?,?,?,?,?,?,?,?)',('post','clip','account',1,'published',now,'abc','https://www.youtube.com/watch?v=abc','{}',None,now))
        c.execute('INSERT INTO submissions VALUES(?,?,?,?,?,?)',('submission','post','pending',now+1800,'',now))
    bridge.set_setting('submission_helper_enabled','true')
    return campaign


def test_queue_claim_is_exclusive_and_requires_matching_receipt(queue):
    job=bridge.claim()
    assert job['post_url']=='https://www.youtube.com/watch?v=abc'
    assert bridge.claim() is None
    with pytest.raises(ValueError):bridge.finish({'id':job['id'],'nonce':'wrong','status':'submitted','receipt':'Not a real matching lease'})
    bridge.finish({'id':job['id'],'nonce':job['nonce'],'status':'submitted','receipt':'Portal showed Clip submitted for exact public URL'})
    assert db.get('submissions','submission')['status']=='submitted'
    assert bridge.claim() is None


def test_browser_crash_does_not_resubmit(queue):
    bridge.claim()
    with db.connect() as c:
        row=db.get('submissions','submission');lease=json.loads(row['evidence']);lease['expires']=time.time()-1
        c.execute('UPDATE submissions SET evidence=? WHERE id=?',(json.dumps(lease),'submission'))
    recovery=bridge.claim()
    assert recovery['verify_only'] is True
    assert recovery['post_url']==job_url()


def job_url():
    return 'https://www.youtube.com/watch?v=abc'


def test_lost_ack_can_repeat_receipt_without_changing_it(queue):
    job=bridge.claim()
    body={'id':job['id'],'nonce':job['nonce'],'status':'submitted','receipt':'Actual portal submission confirmation for exact post'}
    bridge.finish(body);bridge.finish(body)
    assert db.get('submissions','submission')['evidence']==body['receipt']


def test_lost_reconciliation_stops_instead_of_repeating_forever(queue):
    with db.connect() as c:c.execute("UPDATE submissions SET status='uncertain'")
    job=bridge.claim()
    assert job['verify_only']
    row=db.get('submissions','submission');lease=json.loads(row['evidence']);lease['expires']=time.time()-1
    with db.connect() as c:c.execute('UPDATE submissions SET evidence=?',(json.dumps(lease),))
    assert bridge.claim() is None
    assert db.get('submissions','submission')['status']=='needs_attention'


@pytest.mark.parametrize('change',[{'terms_checked':0},{'deadline':1},{'url':'https://evil.example/c/campaigns/565184e8-b802-4b36-8508-dd9b82949e23'}])
def test_stale_or_unapproved_campaign_is_not_claimed(queue,change):
    with db.connect() as c:c.execute('UPDATE campaigns SET data=? WHERE id=?',(json.dumps(queue|change),'campaign'))
    assert bridge.claim() is None


def test_private_posts_and_short_deadlines_are_not_claimed(queue):
    with db.connect() as c:c.execute("UPDATE publications SET status='private_uploaded'")
    assert bridge.claim() is None
    with db.connect() as c:
        c.execute("UPDATE publications SET status='published'")
        c.execute('UPDATE submissions SET deadline=?',(time.time()+40,))
    assert bridge.claim() is None
    assert db.get('submissions','submission')['status']=='needs_attention'


def test_http_bridge_rejects_unpaired_web_pages(queue):
    server=ThreadingHTTPServer(('127.0.0.1',0),bridge.Handler);server.pairing_key='test-pairing'
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        def request(origin,key):
            connection=HTTPConnection('127.0.0.1',server.server_port)
            connection.request('POST','/claim','{}',headers={'Host':f'127.0.0.1:{bridge.PORT}','Origin':origin,'Authorization':'Bearer '+key,'Content-Type':'application/json'})
            response=connection.getresponse();status=response.status;data=response.read();connection.close();return status,json.loads(data)
        assert request('https://contentrewards.com','test-pairing')[0]==403
        assert request('chrome-extension://'+'a'*32,'bad-pairing')[0]==403
        status,result=request('chrome-extension://'+'a'*32,'test-pairing')
        assert status==200 and result['job']['id']=='submission'
        assert 'secret' not in json.dumps(result)
    finally:server.shutdown();server.server_close()


def test_enabled_helper_requires_recent_chrome_heartbeat(queue):
    assert not bridge.ready()
    bridge.claim()
    assert bridge.ready()
    bridge.set_setting('submission_helper_heartbeat',str(time.time()-100))
    assert not bridge.ready()
