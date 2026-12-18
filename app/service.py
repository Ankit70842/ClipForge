import hashlib
import json
import time
from datetime import datetime,timedelta,timezone
from pathlib import Path
from uuid import uuid4
from urllib.parse import urlsplit
from app import db,config
from app.models import Campaign

IST=timezone(timedelta(hours=5,minutes=30))

def campaign_guard(cid, revision=None, platform=None):
    row=db.get('campaigns',cid)
    c=Campaign.model_validate(row['data'])
    if row['status']!='active' or row['approved_revision']!=row['revision'] or revision is not None and revision!=row['revision']:
        raise ValueError('Campaign is paused or its current revision needs approval')
    if not c.deadline or c.deadline<=time.time():
        raise ValueError('Campaign deadline has passed')
    if not c.terms_checked or time.time()-c.terms_checked>86400:
        raise ValueError('Reconfirm campaign terms and budget; last check is over 24 hours old')
    if platform and platform not in c.platforms:
        raise ValueError('Platform is not authorized by this campaign')
    return c,row

def save_campaign(body, cid=None):
    cid=cid or str(uuid4())
    with db.connect() as c:
        old=c.execute('SELECT id FROM campaigns WHERE id=?',(cid,)).fetchone()
        if old:
            c.execute("UPDATE campaigns SET data=?,revision=revision+1,status='draft',approved_revision=NULL WHERE id=?",(body.model_dump_json(),cid))
            c.execute("UPDATE publications SET status='blocked',error='Campaign changed; approve and reschedule' WHERE clip_id IN (SELECT id FROM clips WHERE campaign_id=?) AND status IN ('queued','processing')",(cid,))
        else:
            c.execute('INSERT INTO campaigns(id,data,created) VALUES(?,?,?)',(cid,body.model_dump_json(),time.time()))
    return db.get('campaigns',cid)

def approve(cid):
    row=db.get('campaigns',cid);body=Campaign.model_validate(row['data'])
    if not body.accepted or len(body.rights_evidence.strip())<10 or not body.deadline or body.deadline<=time.time():
        raise ValueError('Confirm campaign acceptance, source permissions and a future deadline')
    if not body.account_ids:
        raise ValueError('Select dedicated posting accounts')
    for aid in body.account_ids:
        account=db.get('accounts',aid)
        if account['platform'] not in body.platforms:
            raise ValueError('Selected account platform is not allowed')
    body=body.model_copy(update={'terms_checked':time.time()})
    with db.connect() as c:
        c.execute("UPDATE campaigns SET status='active',approved_revision=revision,data=? WHERE id=? AND revision=?",(body.model_dump_json(),cid,row['revision']))
    db.event('Campaign approved: '+body.name)
    return db.get('campaigns',cid)

def file_hash(path,guard=lambda:None):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        while block:=f.read(1024*1024):
            guard();h.update(block)
    return h.hexdigest()

def import_source(body):
    campaign_guard(body.campaign_id)
    sid=str(uuid4());status='queued';path=None;name='Source video'
    if body.path:
        p=Path(body.path).expanduser().resolve(strict=True)
        if not p.is_file() or p.suffix.lower() not in {'.mp4','.mov','.mkv','.webm'}:
            raise ValueError('Choose a local MP4, MOV, MKV or WebM file')
        path=str(p);name=p.name
    else:
        from app.network import public_url
        public_url(body.url)
        host=urlsplit(body.url).hostname
        name=Path(urlsplit(body.url).path).name or host
        if host in {'youtube.com','www.youtube.com','youtu.be','m.youtube.com'}:
            status='needs_file'
        else:
            public_url(body.url,db.get('campaigns',body.campaign_id)['data']['allowed_hosts'])
    with db.connect() as c:
        c.execute('INSERT INTO sources(id,campaign_id,name,path,url,status,data,created) VALUES(?,?,?,?,?,?,?,?)',
                  (sid,body.campaign_id,name,path,body.url,status,json.dumps({'evidence':body.evidence}),time.time()))
        if status=='queued':db.enqueue('ingest',sid,c)
    return db.get('sources',sid)

def next_slot(c,account_id,campaign,now=None):
    now=now or time.time()
    day=datetime.fromtimestamp(now,IST).replace(hour=0,minute=0,second=0,microsecond=0)
    reservations=c.execute("SELECT due FROM publications WHERE account_id=? AND status NOT IN ('cancelled','failed','blocked')",(account_id,)).fetchall()
    occupied=[r[0] for r in reservations]
    for offset in range(8):
        date=day+timedelta(days=offset)
        for hour in sorted(campaign.posting_hours):
            slot=date.replace(hour=hour,minute=30).timestamp()
            if slot<now+60 or slot>=campaign.deadline:continue
            count=sum(datetime.fromtimestamp(t,IST).date()==date.date() for t in occupied)
            if count<campaign.daily_limit and all(abs(slot-t)>=90*60 for t in occupied):return slot
    raise ValueError('No free posting slot before campaign deadline')

def schedule(clip_id,private=False):
    clip=db.get('clips',clip_id)
    campaign,_=campaign_guard(clip['campaign_id'],clip['revision'])
    if private and not any(db.get('accounts',aid)['platform']=='youtube' for aid in campaign.account_ids):
        raise ValueError('This campaign has no YouTube account for a private test')
    if clip['status']!='ready':raise ValueError('Clip must pass quality review before scheduling')
    if not clip['path'] or file_hash(clip['path'])!=clip['hash']:raise ValueError('Rendered file changed; render it again')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        for aid in campaign.account_ids:
            account=db.get('accounts',aid)
            if private and account['platform']!='youtube':continue
            prior=c.execute('SELECT * FROM publications WHERE clip_id=? AND account_id=?',(clip_id,aid)).fetchone()
            if prior:
                pdata=json.loads(prior['data'])
                if private and prior['status'] in ('queued','needs_attention') and pdata.get('phase')=='new':
                    pdata['private']=True
                    c.execute("UPDATE publications SET status='queued',due=?,data=?,error=NULL WHERE id=?",(time.time(),json.dumps(pdata),prior['id']))
                elif not private and prior['status']=='private_uploaded':
                    pdata['private']=False
                    c.execute("UPDATE publications SET status='queued',due=?,data=?,error=NULL WHERE id=?",(next_slot(c,aid,campaign),json.dumps(pdata),prior['id']))
                continue
            due=time.time() if private else next_slot(c,aid,campaign)
            pid=str(uuid4())
            c.execute('INSERT INTO publications(id,clip_id,account_id,revision,status,due,data,created) VALUES(?,?,?,?,?,?,?,?)',
                (pid,clip_id,aid,clip['revision'],'queued',due,json.dumps({'phase':'new','file_hash':clip['hash'],'private':private}),time.time()))
    return {'scheduled':True}

def edit_clip(cid,body):
    row=db.get('clips',cid)
    campaign,crow=campaign_guard(row['campaign_id'])
    source=db.get('sources',row['source_id'])
    if not campaign.min_duration<=body.end-body.start<=campaign.max_duration or body.end>source['data'].get('duration',0):
        raise ValueError('Trim must fit the source and campaign duration limits')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        if c.execute("SELECT 1 FROM publications WHERE clip_id=? AND status NOT IN ('cancelled','blocked','failed')",(cid,)).fetchone():
            raise ValueError('Cancel queued posts first; published or uncertain clips cannot be edited')
        c.execute("DELETE FROM submissions WHERE publication_id IN (SELECT id FROM publications WHERE clip_id=? AND status IN ('cancelled','blocked','failed'))",(cid,))
        c.execute("DELETE FROM publications WHERE clip_id=? AND status IN ('cancelled','blocked','failed')",(cid,))
        data=row['data']|body.model_dump(exclude={'start','end'})|{'reviewed':True}
        c.execute("UPDATE clips SET start=?,end=?,revision=?,data=?,status='queued',path=NULL,hash=NULL WHERE id=?",(body.start,body.end,crow['revision'],json.dumps(data),cid))
        db.enqueue('render',cid,c)
    return db.get('clips',cid)
