"""Clips: a headless campaign clipping and upload runner. No dashboard required."""
import argparse
import json
import subprocess
import sys
import time
import webbrowser
from http.server import HTTPServer,BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs,urlsplit
from app import config,db,service,publishing,worker
from app.models import Campaign,SourceImport,ClipEdit,Ledger

def output(value):print(json.dumps(value,indent=2,default=str))
def load(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))

def start_worker():
    config.prepare()
    flags=getattr(subprocess,'CREATE_NO_WINDOW',0)|getattr(subprocess,'CREATE_NEW_PROCESS_GROUP',0)|getattr(subprocess,'DETACHED_PROCESS',0)
    with (config.DATA/'worker.log').open('ab') as log:
        subprocess.Popen([sys.executable,str(config.ROOT/'supervisor.py')],cwd=config.ROOT,stdin=subprocess.DEVNULL,stdout=log,stderr=log,creationflags=flags,close_fds=True)
    return {'worker':'launched independently','log':str(config.DATA/'worker.log'),'note':'Startup is not upload completion. Use status for confirmed outcomes.'}

def clipflow_client():
    import sqlite3
    from app.secrets import CredentialStore
    root=config.ROOT.parent/'clipflow'
    # Only reuse the app client, never its channel tokens or publishing policy.
    with sqlite3.connect((root/'data/clipflow.db').as_uri()+'?mode=ro&immutable=1',uri=True) as c:
        row=c.execute('SELECT credential_ref FROM youtube_app WHERE id=1').fetchone()
    if not row:raise ValueError('Clipflow has no existing Google app client')
    return {'installed':json.loads(CredentialStore(root/'data/credentials').read(row[0]))}

def youtube_connect(client,expected_channel=None):
    result=publishing.oauth_start(client if isinstance(client,dict) else load(client),expected_channel);outcome={}
    class Callback(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed=urlsplit(self.path)
            if parsed.path!='/oauth/callback':self.send_error(404);return
            q=parse_qs(parsed.query)
            try:
                if 'error' in q:raise ValueError('Authorization was declined')
                outcome['account']=publishing.oauth_finish(q.get('state',[''])[0],q.get('code',[''])[0]);message='YouTube connected. You can close this tab.'
            except Exception as e:outcome['error']=str(e) if isinstance(e,ValueError) else type(e).__name__;message='Connection failed. See the local command window.'
            self.send_response(200);self.send_header('Content-Type','text/plain; charset=utf-8');self.send_header('Cache-Control','no-store');self.end_headers();self.wfile.write(message.encode())
        def log_message(self,*args):pass
    with HTTPServer(('127.0.0.1',config.PORT),Callback) as server:
        server.timeout=1
        print('Authorize the dedicated clipping channel in your browser. Waiting up to 10 minutes.',flush=True)
        chrome=Path('C:/Program Files/Google/Chrome/Application/chrome.exe')
        if chrome.is_file():webbrowser.BackgroundBrowser(str(chrome)).open(result['url'])
        else:webbrowser.open(result['url'])
        deadline=time.monotonic()+600
        while not outcome and time.monotonic()<deadline:server.handle_request()
    if outcome.get('error'):raise ValueError(outcome['error'])
    if not outcome:raise ValueError('Authorization timed out; rerun connect-youtube')
    return outcome['account']

def review_clip(cid):
    row=db.get('clips',cid);service.campaign_guard(row['campaign_id'],row['revision'])
    if not row['path'] or not row['data'].get('quality',{}).get('full_decode') or service.file_hash(row['path'])!=row['hash']:
        raise ValueError('A complete validated preview is required')
    with db.connect() as c:c.execute("UPDATE clips SET status='ready',data=? WHERE id=?",(json.dumps(row['data']|{'reviewed':True}),cid))
    return service.schedule(cid)

def main(argv=None):
    p=argparse.ArgumentParser(description='Clip authorized campaign footage and upload it. No app or website required.')
    sub=p.add_subparsers(dest='command',required=True)
    status=sub.add_parser('status',help='Show accounts, jobs, files and confirmed upload results');status.add_argument('--json',action='store_true')
    yt=sub.add_parser('connect-youtube',help='Authorize a dedicated YouTube channel in Chrome');yt.add_argument('client_json',nargs='?');yt.add_argument('--clipflow-client',action='store_true');yt.add_argument('--expected-channel')
    ig=sub.add_parser('connect-instagram',help='Verify a managed Instagram professional account');ig.add_argument('connection_json',nargs='?');ig.add_argument('--browser-import',action='store_true');ig.add_argument('--expected-username');ig.add_argument('--expected-page-name');ig.add_argument('--expires-at',type=float)
    camp=sub.add_parser('campaign',help='Import a campaign configuration');camp.add_argument('file');camp.add_argument('--id');camp.add_argument('--approve',action='store_true')
    approve=sub.add_parser('approve',help='Approve campaign rules once for unattended posts');approve.add_argument('campaign_id')
    confirm=sub.add_parser('reconfirm',help='Confirm current campaign terms/budget');confirm.add_argument('campaign_id');confirm.add_argument('--evidence',required=True)
    add=sub.add_parser('add',help='Import authorized footage and queue clipping');add.add_argument('--campaign',required=True);source=add.add_mutually_exclusive_group(required=True);source.add_argument('--file');source.add_argument('--url');add.add_argument('--evidence',required=True)
    run=sub.add_parser('run',help='Import a campaign and source, then start independent processing');run.add_argument('--campaign-file',required=True);run.add_argument('--source',required=True);run.add_argument('--evidence',required=True);run.add_argument('--approve-campaign',action='store_true')
    work=sub.add_parser('worker',help='Run processing or start it in the background');work.add_argument('--background',action='store_true');work.add_argument('--once',action='store_true')
    for name in ('pause','resume'):sub.add_parser(name)
    review=sub.add_parser('review',help='Approve an uncertain clip after viewing the output file');review.add_argument('clip_id')
    edit=sub.add_parser('edit',help='Change a clip using a JSON trim/caption configuration');edit.add_argument('clip_id');edit.add_argument('file')
    upload=sub.add_parser('upload',help='Schedule a ready clip or run a private YouTube test');upload.add_argument('clip_id');upload.add_argument('--private-test',action='store_true')
    reconcile=sub.add_parser('reconcile',help='Verify an existing post after an uncertain upload');reconcile.add_argument('publication_id');reconcile.add_argument('--post-id',required=True)
    cancel=sub.add_parser('cancel',help='Cancel a pending post');cancel.add_argument('publication_id')
    retry=sub.add_parser('retry',help='Retry a failed local processing job');retry.add_argument('job_id')
    retry_upload=sub.add_parser('retry-upload',help='Retry a safe upload phase after fixing authorization or campaign terms');retry_upload.add_argument('publication_id')
    submit=sub.add_parser('submitted',help='Record a campaign portal submission receipt');submit.add_argument('submission_id');submit.add_argument('--evidence',required=True);submit.add_argument('--status',choices=['submitted','approved','rejected'],default='submitted')
    earning=sub.add_parser('earnings',help='Record estimated, approved or received earnings');earning.add_argument('file')
    sub.add_parser('discover',help='Queue bounded public campaign discovery')
    helper=sub.add_parser('helper',help='Prepare or disable the local Chrome submission helper; no Codex needed')
    helper.add_argument('--setup',action='store_true')
    helper.add_argument('--disable',action='store_true')
    inbox=sub.add_parser('inbox',help='Watch a folder for finished authorized campaign footage')
    inbox.add_argument('campaign_id');inbox.add_argument('--folder',required=True);inbox.add_argument('--evidence',required=True)
    a=p.parse_args(argv);db.init()
    if a.command=='status':
        accounts=[{k:v for k,v in r.items() if k not in ('secret_ref',)} for r in db.rows('accounts')]
        info={'accounts':accounts,'campaigns':db.rows('campaigns'),'sources':db.rows('sources'),'clips':db.rows('clips'),'publications':db.rows('publications'),'submissions':db.rows('submissions'),'jobs':db.rows('jobs'),'events':db.rows('events')[:10],'leads':db.rows('leads'),'paused':db.paused()}
        if a.json:output(info)
        else:
            print('CLIPS — '+('paused' if info['paused'] else 'enabled'))
            for group in ('accounts','campaigns','sources','clips','publications','submissions','jobs'):
                print('\n'+group.upper())
                if not info[group]:print('  None yet')
                for r in info[group]:
                    name=r.get('name') or r.get('url') or r.get('data',{}).get('name') or r.get('data',{}).get('title') or r.get('kind','')
                    print(' ',r['id'],r.get('status',r.get('platform','')),name)
                    if r.get('path'):print('   File:',r['path'])
                    if r.get('error'):print('   Action:',r['error'])
            if not accounts:print('\nNext: connect-youtube CLIENT.json or connect-instagram CONNECTION.json')
        return 0
    if a.command=='connect-youtube':
        if bool(a.client_json)==bool(a.clipflow_client):raise ValueError('Choose a client JSON or --clipflow-client')
        output(youtube_connect(clipflow_client() if a.clipflow_client else a.client_json,a.expected_channel))
    elif a.command=='connect-instagram':
        if a.browser_import:
            if a.connection_json or not a.expected_username or not a.expected_page_name or not a.expires_at:raise ValueError('Browser import needs expected username, exact Page name and actual expires-at')
            from app.instagram_import import receive
            output(receive(a.expected_username,a.expected_page_name,a.expires_at))
        elif a.connection_json:output(publishing.instagram_connect(load(a.connection_json)))
        else:raise ValueError('Choose a local connection JSON or --browser-import')
    elif a.command=='campaign':
        row=service.save_campaign(Campaign.model_validate(load(a.file)),a.id)
        output(service.approve(row['id']) if a.approve else row)
    elif a.command=='approve':output(service.approve(a.campaign_id))
    elif a.command=='reconfirm':
        if len(a.evidence.strip())<10:raise ValueError('Record evidence of current terms and available budget')
        row=db.get('campaigns',a.campaign_id);data=row['data']|{'terms_checked':time.time(),'remaining_budget':a.evidence[:300]}
        with db.connect() as c:c.execute('UPDATE campaigns SET data=? WHERE id=?',(json.dumps(data),a.campaign_id))
        output({'reconfirmed':True})
    elif a.command=='add':output(service.import_source(SourceImport(campaign_id=a.campaign,path=a.file or '',url=a.url or '',evidence=a.evidence)))
    elif a.command=='run':
        row=service.save_campaign(Campaign.model_validate(load(a.campaign_file)))
        if not a.approve_campaign:output({'campaign_id':row['id'],'next':'Review the saved campaign and run approve CAMPAIGN_ID, then add footage.'});return 0
        service.approve(row['id']);source=service.import_source(SourceImport(campaign_id=row['id'],path=a.source,evidence=a.evidence))
        output({'campaign_id':row['id'],'source_id':source['id'],**start_worker()})
    elif a.command=='worker':
        if a.background:output(start_worker())
        elif a.once:
            from filelock import FileLock
            with FileLock(str(config.DATA/'worker.lock'),timeout=0):output({'worked':worker.tick()})
        else:worker.main()
    elif a.command in ('pause','resume'):
        with db.connect() as c:c.execute("UPDATE settings SET value=? WHERE key='paused'",('true' if a.command=='pause' else 'false',))
        output({'paused':a.command=='pause'})
    elif a.command=='review':output(review_clip(a.clip_id))
    elif a.command=='edit':output(service.edit_clip(a.clip_id,ClipEdit.model_validate(load(a.file))))
    elif a.command=='upload':output(service.schedule(a.clip_id,private=a.private_test))
    elif a.command=='reconcile':output(publishing.reconcile(a.publication_id,a.post_id))
    elif a.command=='cancel':
        with db.connect() as c:
            n=c.execute("UPDATE publications SET status='cancelled' WHERE id=? AND status IN ('queued','needs_attention','blocked')",(a.publication_id,)).rowcount
            if not n:raise ValueError('Only pending posts can be cancelled; reconcile uncertain writes first')
        output({'cancelled':True})
    elif a.command=='retry':
        with db.connect() as c:
            n=c.execute("UPDATE jobs SET status='queued',available=?,error=NULL WHERE id=? AND status='failed' AND attempts<3",(time.time(),a.job_id)).rowcount
            if not n:raise ValueError('Only failed jobs with fewer than three attempts can be retried')
        output({'queued':True})
    elif a.command=='retry-upload':
        pub=db.get('publications',a.publication_id);clip=db.get('clips',pub['clip_id'])
        service.campaign_guard(clip['campaign_id'],pub['revision'])
        if pub['status'] not in ('needs_attention','blocked') or pub['data'].get('phase') not in ('new','upload','uploaded','ig_container','ig_published'):
            raise ValueError('This upload needs reconciliation before another write')
        publishing.update(pub['id'],'queued',retries=0,next_step=0)
        output({'queued':True})
    elif a.command=='submitted':
        db.get('submissions',a.submission_id)
        if len(a.evidence.strip())<10:raise ValueError('Record the actual portal receipt or submission evidence')
        with db.connect() as c:c.execute('UPDATE submissions SET status=?,evidence=?,updated=? WHERE id=?',(a.status,a.evidence,time.time(),a.submission_id))
        output({'saved':True})
    elif a.command=='earnings':
        l=Ledger.model_validate(load(a.file));db.get('campaigns',l.campaign_id)
        from uuid import uuid4
        with db.connect() as c:c.execute('INSERT INTO ledger VALUES(?,?,?,?,?,?,?)',(str(uuid4()),l.campaign_id,l.kind,l.currency,str(l.amount),l.evidence,time.time()))
        output({'saved':True})
    elif a.command=='discover':output({'job_id':db.enqueue('discover','public-directories')})
    elif a.command=='helper':
        from app import submission_bridge as bridge
        if a.setup and a.disable:raise ValueError('Choose setup or disable')
        if a.setup:output(bridge.setup())
        elif a.disable:bridge.set_setting('submission_helper_enabled','false');output({'helper':'disabled'})
        else:output({'enabled':bridge.setting('submission_helper_enabled')=='true','browser_connected':bridge.ready() if bridge.setting('submission_helper_enabled')=='true' else False,'folder':str(config.ROOT/'chrome-helper')})
    elif a.command=='inbox':
        from app import inbox
        output(inbox.configure(a.campaign_id,a.folder,a.evidence))
    return 0

if __name__=='__main__':
    try:raise SystemExit(main())
    except (ValueError,OSError) as e:print('Action required: '+str(e),file=sys.stderr);raise SystemExit(1)
