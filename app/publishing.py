"""Official API adapters with durable phases and conservative uncertain-write handling."""
import base64
import hashlib
import json
import secrets
import time
from urllib.parse import urlencode,urlsplit
from uuid import uuid4
import httpx
from app import db,config
from app.secrets import CredentialStore
from app.service import campaign_guard,file_hash

def store():return CredentialStore(config.DATA/'credentials')

class ProviderError(ValueError):
    def __init__(self,status):
        self.status=status
        super().__init__(f'Platform request failed (HTTP {status}); check account access or quota')

class Transport:
    def request(self,method,url,**kwargs):
        p=urlsplit(url)
        if p.scheme!='https' or p.hostname not in {'oauth2.googleapis.com','www.googleapis.com','graph.facebook.com','rupload.facebook.com'} or p.port not in (None,443) or p.username or p.password:
            raise ValueError('Unexpected platform API destination')
        try:
            with httpx.Client(timeout=60,follow_redirects=False,trust_env=False) as c:
                r=c.request(method,url,**kwargs)
                if r.status_code not in (200,201,204,308):raise ProviderError(r.status_code)
                if len(r.content)>4*1024**2:raise ValueError('Platform response exceeded limit')
                return r.status_code,dict(r.headers),r.json() if r.content else {}
        except httpx.HTTPError:
            raise ProviderError(0) from None

http=Transport()

def request(method,url,token=None,**kwargs):
    headers=kwargs.pop('headers',{})
    if token:headers.setdefault('Authorization','Bearer '+token)
    return http.request(method,url,headers=headers,**kwargs)

def save_account(platform,target,name,credentials,data):
    with db.connect() as c:
        old=c.execute('SELECT id FROM accounts WHERE platform=? AND target=?',(platform,target)).fetchone()
        aid=old[0] if old else str(uuid4())
        ref=store().write(json.dumps(credentials))
        if old:
            # New authorization may change its capabilities; do not inherit a private-test claim.
            c.execute('UPDATE accounts SET name=?,secret_ref=?,data=? WHERE id=?',(name,ref,json.dumps(data),aid))
        else:c.execute('INSERT INTO accounts VALUES(?,?,?,?,?,?,?)',(aid,platform,target,name,ref,json.dumps(data),time.time()))
    return {'id':aid,'platform':platform,'name':name,'target':target,'data':data}

def oauth_start(client,expected_channel=None):
    cfg=client.get('installed',{})
    if not cfg.get('client_id') or not cfg.get('client_secret'):raise ValueError('Import a Google Desktop OAuth client JSON')
    state=secrets.token_urlsafe(32);verifier=secrets.token_urlsafe(48)
    redirect=f'http://127.0.0.1:{config.PORT}/oauth/callback'
    ref=store().write(json.dumps({'client_id':cfg['client_id'],'client_secret':cfg['client_secret'],'verifier':verifier,'redirect_uri':redirect,'expected_channel':expected_channel}))
    with db.connect() as c:
        c.execute('DELETE FROM oauth WHERE expires<?',(time.time(),))
        if c.execute('SELECT count(*) FROM oauth').fetchone()[0]>=10:raise ValueError('Too many pending account connections')
        c.execute('INSERT INTO oauth VALUES(?,?,?)',(hashlib.sha256(state.encode()).hexdigest(),ref,time.time()+600))
    params={'client_id':cfg['client_id'],'redirect_uri':redirect,'response_type':'code','state':state,'access_type':'offline','prompt':'consent',
        'scope':'https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly https://www.googleapis.com/auth/youtube.force-ssl',
        'code_challenge':base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('='),'code_challenge_method':'S256'}
    return {'url':'https://accounts.google.com/o/oauth2/v2/auth?'+urlencode(params)}

def oauth_finish(state,code):
    key=hashlib.sha256(state.encode()).hexdigest()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        row=c.execute('SELECT * FROM oauth WHERE state=?',(key,)).fetchone()
        if not row or row['expires']<time.time():raise ValueError('Authorization expired or was already used')
        cfg=json.loads(store().read(row['secret_ref']))
        c.execute('DELETE FROM oauth WHERE state=?',(key,))
    _,_,tokens=request('POST','https://oauth2.googleapis.com/token',data={'client_id':cfg['client_id'],'client_secret':cfg['client_secret'],'code':code,'code_verifier':cfg['verifier'],'redirect_uri':cfg['redirect_uri'],'grant_type':'authorization_code'})
    _,_,identity=request('GET','https://www.googleapis.com/youtube/v3/channels',tokens['access_token'],params={'part':'snippet','mine':'true'})
    channels=identity.get('items',[])
    if len(channels)!=1 or not tokens.get('refresh_token'):raise ValueError('Select one YouTube channel and grant offline access')
    channel=channels[0]
    if cfg.get('expected_channel') and channel['id']!=cfg['expected_channel']:raise ValueError('Selected YouTube channel differs from the intended clipping channel; reconnect and select ClipRally')
    tokens.update(client_id=cfg['client_id'],client_secret=cfg['client_secret'],expires_at=time.time()+int(tokens.get('expires_in',3600)))
    store().delete(row['secret_ref'])
    return save_account('youtube',channel['id'],channel['snippet']['title'],tokens,{'identity_verified':True,'private_test':False,'live_tested':False})

def instagram_connect(body):
    # Import a user authorization; obtain the selected managed Page's token server-side.
    token=body.get('access_token','');page_id=str(body.get('page_id',''));expiry=body.get('expires_at');version=body.get('graph_version','v27.0')
    import re
    expected_page=body.get('expected_page_name','').strip()
    if len(token)<12 or (not page_id.isdigit() and not (not page_id and expected_page)) or not isinstance(expiry,(float,int)) or expiry<=time.time() or not re.fullmatch(r'v\d{2}\.0',version):
        raise ValueError('Import access_token, a Page ID or exact expected_page_name, future expires_at and valid graph_version')
    base='https://graph.facebook.com/'+version
    _,_,pages=request('GET',base+'/me/accounts',token,params={'fields':'id,name,access_token,tasks,instagram_business_account','limit':100})
    matches=[p for p in pages.get('data',[]) if (str(p['id'])==page_id if page_id else p.get('name')==expected_page) and ('CREATE_CONTENT' in p.get('tasks',[]) or 'MANAGE' in p.get('tasks',[]))]
    page=matches[0] if len(matches)==1 else None
    if not page or not page.get('access_token') or not page.get('instagram_business_account'):raise ValueError('Selected Page needs content permission and a linked professional Instagram account')
    page_id=str(page['id'])
    target=str(page['instagram_business_account']['id'])
    _,_,identity=request('GET',base+'/'+target,page['access_token'],params={'fields':'id,username'})
    if body.get('expected_username','').lstrip('@')!=identity.get('username'):raise ValueError('Instagram username does not match expected_username')
    request('GET',base+'/'+target+'/content_publishing_limit',page['access_token'],params={'fields':'quota_usage,config'})
    return save_account('instagram',target,'@'+identity['username'],{'access_token':page['access_token'],'expires_at':expiry},
                        {'identity_verified':True,'page_id':page_id,'graph_version':version,'username':identity['username'],'live_tested':False})

def credentials(account):
    cfg=json.loads(store().read(account['secret_ref']))
    if cfg.get('expires_at',0)<time.time()+120:
        if account['platform']!='youtube':raise ValueError('Instagram authorization expired; reconnect the account')
        _,_,fresh=request('POST','https://oauth2.googleapis.com/token',data={'client_id':cfg['client_id'],'client_secret':cfg['client_secret'],'refresh_token':cfg['refresh_token'],'grant_type':'refresh_token'})
        cfg.update(fresh,expires_at=time.time()+int(fresh.get('expires_in',3600)))
        store().replace(account['secret_ref'],json.dumps(cfg))
    return cfg['access_token']

def update(pid,status=None,**values):
    with db.connect() as c:
        row=c.execute('SELECT data,status FROM publications WHERE id=?',(pid,)).fetchone()
        data=json.loads(row['data']);data.update(values)
        c.execute('UPDATE publications SET status=?,data=?,error=NULL WHERE id=?',(status or row['status'],json.dumps(data),pid))

def guard(pub,account):
    if db.paused():raise ValueError('Automation is paused')
    current=db.get('publications',pub['id'])
    if current['status'] not in ('queued','processing','sending'):raise ValueError('This publication is cancelled or requires attention')
    clip=db.get('clips',pub['clip_id'])
    campaign,_=campaign_guard(clip['campaign_id'],pub['revision'],account['platform'])
    if account['id'] not in campaign.account_ids:raise ValueError('Account is no longer approved for this campaign')
    if not pub['data'].get('private'):
        if campaign.url.startswith('https://contentrewards.com/c/campaigns/'):
            from app.submission_bridge import ready
            if not ready():raise ValueError('Chrome campaign helper is offline. Open Chrome and enable the helper before publishing.')
        from datetime import datetime
        from app.service import IST
        today=datetime.fromtimestamp(time.time(),IST).date()
        sent=sum(1 for p in db.rows('publications') if p['account_id']==account['id'] and p['status']=='published' and datetime.fromtimestamp(p['data'].get('published_at',p['created']),IST).date()==today)
        if sent>=campaign.daily_limit:raise ValueError('Actual daily posting limit reached; retry on the next permitted day')
    if clip['status']!='ready' or clip['hash']!=pub['data']['file_hash'] or file_hash(clip['path'])!=clip['hash']:raise ValueError('Clip file or review status changed')
    return clip,campaign

def complete(pub,external_id,url):
    if not external_id:raise ValueError('Missing post ID; reconcile this upload')
    private=pub['data'].get('private',False)
    with db.connect() as c:
        pdata=pub['data']|{'published_at':time.time()}|({'phase':'uploaded','video_id':external_id} if db.get('accounts',pub['account_id'])['platform']=='youtube' else {})
        c.execute('UPDATE publications SET status=?,external_id=?,url=?,data=?,error=NULL WHERE id=?',('private_uploaded' if private else 'published',external_id,url,json.dumps(pdata),pub['id']))
        account=db.get('accounts',pub['account_id']);data=account['data']|({'private_test':True} if private else {'live_tested':True})
        c.execute('UPDATE accounts SET data=? WHERE id=?',(json.dumps(data),account['id']))
        if not private:
            from app.models import Campaign
            clip=db.get('clips',pub['clip_id']);campaign=Campaign.model_validate(db.get('campaigns',clip['campaign_id'])['data'])
            c.execute('INSERT OR IGNORE INTO submissions(id,publication_id,deadline,updated) VALUES(?,?,?,?)',(str(uuid4()),pub['id'],min(campaign.deadline,time.time()+campaign.submission_window_minutes*60),time.time()))
    db.event(('Private upload confirmed: ' if private else 'Published; campaign submission required: ')+url)

def step(pid):
    pub=db.get('publications',pid);account=db.get('accounts',pub['account_id']);clip,campaign=guard(pub,account)
    token=credentials(account);data=pub['data'];phase=data.get('phase','new');path=__import__('pathlib').Path(clip['path'])
    title=clip['data']['title'];description='\n'.join(filter(None,[title,campaign.attribution,campaign.disclosure,campaign.hashtags]))
    def write(method,url,**kwargs):
        # A crash from this point needs reconciliation unless the resumable session proves state.
        guard(db.get('publications',pid),db.get('accounts',account['id']))
        update(pid,'sending',write_started=time.time())
        return request(method,url,token,**kwargs)
    if account['platform']=='youtube':
        if not data.get('private') and not account['data'].get('private_test'):
            raise ValueError('Run a private YouTube upload test before public automation')
        if phase=='new':
            _,headers,_=write('POST','https://www.googleapis.com/upload/youtube/v3/videos',params={'uploadType':'resumable','part':'snippet,status,paidProductPlacementDetails'},json={'snippet':{'title':title[:100],'description':description,'categoryId':'24'},'status':{'privacyStatus':'private','selfDeclaredMadeForKids':campaign.made_for_kids,'containsSyntheticMedia':campaign.altered_media},'paidProductPlacementDetails':{'hasPaidProductPlacement':campaign.paid_promotion}},headers={'X-Upload-Content-Type':'video/mp4','X-Upload-Content-Length':str(path.stat().st_size)})
            uri=headers.get('location','');p=urlsplit(uri)
            if p.scheme!='https' or p.hostname!='www.googleapis.com' or p.username or p.port not in (None,443):raise ValueError('Unexpected upload session location')
            ref=store().write(uri);update(pid,'processing',phase='upload',session_ref=ref,offset=0);return
        if phase=='upload':
            uri=store().read(data['session_ref']);total=path.stat().st_size
            # Probe committed bytes before every chunk, including after a process restart.
            code,headers,result=request('PUT',uri,token,headers={'Content-Length':'0','Content-Range':f'bytes */{total}'},content=b'')
            if code in (200,201):
                if not result.get('id'):raise ValueError('Missing uploaded video ID')
                update(pid,'processing',phase='uploaded',video_id=result['id']);return
            import re
            match=re.fullmatch(r'bytes=0-(\d+)',headers.get('range',''))
            offset=int(match[1])+1 if match else 0
            if offset>=total:raise ValueError('Upload session returned an invalid offset')
            with path.open('rb') as f:f.seek(offset);chunk=f.read(8*1024**2)
            code,headers,result=write('PUT',uri,headers={'Content-Type':'video/mp4','Content-Length':str(len(chunk)),'Content-Range':f'bytes {offset}-{offset+len(chunk)-1}/{total}'},content=chunk)
            if code in (200,201):
                if not result.get('id'):raise ValueError('Missing uploaded video ID')
                update(pid,'processing',phase='uploaded',video_id=result['id'])
            else:update(pid,'processing',offset=offset+len(chunk))
            return
        video_id=data['video_id']
        if not data.get('private'):
            write('PUT','https://www.googleapis.com/youtube/v3/videos',params={'part':'status'},json={'id':video_id,'status':{'privacyStatus':'public','selfDeclaredMadeForKids':campaign.made_for_kids,'containsSyntheticMedia':campaign.altered_media}})
        _,_,result=request('GET','https://www.googleapis.com/youtube/v3/videos',token,params={'part':'status','id':video_id})
        item=next(iter(result.get('items',[])),{})
        expected='private' if data.get('private') else 'public'
        if item.get('status',{}).get('privacyStatus')!=expected:raise ValueError('YouTube has not confirmed the requested visibility; reconcile in YouTube Studio')
        complete(pub,video_id,'https://www.youtube.com/watch?v='+video_id);return
    base='https://graph.facebook.com/'+account['data'].get('graph_version','v27.0');target=account['target']
    if phase=='new':
        _,_,quota=request('GET',base+'/'+target+'/content_publishing_limit',token,params={'fields':'quota_usage,config'})
        q=next(iter(quota.get('data',[])),{})
        if 'quota_usage' not in q or q['quota_usage']>=q.get('config',{}).get('quota_total',100):raise ValueError('Instagram quota unavailable or exhausted')
        _,_,result=write('POST',base+'/'+target+'/media',data={'media_type':'REELS','upload_type':'resumable','caption':description[:2200],'share_to_feed':'true'})
        container=str(result['id']);uri=result.get('uri',f'https://rupload.facebook.com/ig-api-upload/{account["data"].get("graph_version","v27.0")}/{container}')
        p=urlsplit(uri)
        if p.scheme!='https' or p.hostname!='rupload.facebook.com' or p.username or p.port not in (None,443):raise ValueError('Unexpected Instagram upload location')
        update(pid,'processing',phase='ig_upload',container_id=container,upload_ref=store().write(uri));return
    if phase=='ig_upload':
        uri=store().read(data['upload_ref'])
        with path.open('rb') as f:
            _,_,result=write('POST',uri,headers={'Authorization':'OAuth '+token,'offset':'0','file_size':str(path.stat().st_size),'Content-Length':str(path.stat().st_size)},content=iter(lambda:f.read(1024**2),b''))
        if result.get('success') is not True:raise ValueError('Instagram did not confirm file transfer')
        update(pid,'processing',phase='ig_container',polls=0,next_step=time.time()+30);return
    if phase=='ig_container':
        _,_,result=request('GET',base+'/'+data['container_id'],token,params={'fields':'status_code'})
        if result.get('status_code')!='FINISHED':
            if result.get('status_code') in ('ERROR','EXPIRED','PUBLISHED') or data.get('polls',0)>=20:raise ValueError('Instagram container failed, expired or needs reconciliation')
            update(pid,'processing',polls=data.get('polls',0)+1,next_step=time.time()+30);return
        _,_,result=write('POST',base+'/'+target+'/media_publish',data={'creation_id':data['container_id']})
        update(pid,'processing',phase='ig_published',media_id=str(result['id']));return
    _,_,result=request('GET',base+'/'+data['media_id'],token,params={'fields':'id,permalink'})
    if not result.get('permalink'):raise ValueError('Instagram has not returned a permalink; reconcile the post')
    complete(pub,str(result['id']),result['permalink'])

def reconcile(pid,external_id):
    """Read the provider object and verify ownership before recording an uncertain result."""
    pub=db.get('publications',pid);account=db.get('accounts',pub['account_id']);token=credentials(account)
    if pub['status'] not in ('uncertain','needs_attention','sending'):raise ValueError('Only uncertain or attention-required uploads can be reconciled')
    if account['platform']=='youtube':
        _,_,r=request('GET','https://www.googleapis.com/youtube/v3/videos',token,params={'part':'snippet,status','id':external_id})
        v=next(iter(r.get('items',[])),{})
        if v.get('snippet',{}).get('channelId')!=account['target']:raise ValueError('Video belongs to another channel')
        expected='private' if pub['data'].get('private') else 'public'
        if v.get('status',{}).get('privacyStatus')!=expected:raise ValueError('Video visibility does not match this publication')
        url='https://www.youtube.com/watch?v='+external_id
    else:
        base='https://graph.facebook.com/'+account['data'].get('graph_version','v27.0')
        _,_,r=request('GET',base+'/'+account['target']+'/media',token,params={'fields':'id,permalink','limit':100})
        v=next((v for v in r.get('data',[]) if str(v.get('id'))==external_id),None)
        if not v:raise ValueError('Post was not found among this account’s recent media')
        url=v['permalink']
    complete(pub,external_id,url)
    return {'reconciled':True,'url':url}

def collect_metrics(pid):
    pub=db.get('publications',pid);account=db.get('accounts',pub['account_id']);token=credentials(account)
    if pub['status']!='published':return
    if account['platform']=='youtube':
        _,_,r=request('GET','https://www.googleapis.com/youtube/v3/videos',token,params={'part':'statistics','id':pub['external_id']})
        v=next(iter(r.get('items',[])),{}).get('statistics',{})
        metrics={k:int(v[src]) if src in v else None for k,src in [('views','viewCount'),('likes','likeCount'),('comments','commentCount')]}
    else:
        base='https://graph.facebook.com/'+account['data'].get('graph_version','v27.0')
        _,_,r=request('GET',base+'/'+pub['external_id'],token,params={'fields':'like_count,comments_count'})
        metrics={'likes':r.get('like_count'),'comments':r.get('comments_count'),'views':None}
        try:
            _,_,insights=request('GET',base+'/'+pub['external_id']+'/insights',token,params={'metric':'views,reach,saved,shares'})
            for m in insights.get('data',[]):metrics[m['name']]=m.get('total_value',{}).get('value',next(iter(m.get('values',[])),{}).get('value'))
        except ProviderError:metrics['insights_note']='Insights permission unavailable; views remain unknown'
    update(pid,metrics=metrics,metrics_checked=time.time())
