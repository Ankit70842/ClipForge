import json
import os
import shutil
import threading
import time
from pathlib import Path
from uuid import uuid4
from filelock import FileLock,Timeout
from app import config,db,media,publishing,discovery
from app.service import campaign_guard,file_hash,schedule

class Paused(Exception):pass

def notify(message):
    db.event(message)
    if os.name=='nt':
        try:
            import ctypes
            ctypes.windll.user32.MessageBeep(0x40)
        except Exception:pass

def ingest(sid,guard):
    source=db.get('sources',sid);campaign,_=campaign_guard(source['campaign_id']);folder=config.MEDIA/'sources'/sid
    folder.mkdir(parents=True,exist_ok=True);path=folder/'source.mp4'
    if source['hash'] and path.is_file() and file_hash(path,guard)==source['hash']:
        db.enqueue('analyze',sid);return
    if source['path'] and Path(source['path']).resolve()!=path.resolve():
        original=Path(source['path'])
        if original.stat().st_size>8*1024**3:raise ValueError('Source exceeds 8 GiB limit')
        with original.open('rb') as f,path.with_suffix('.part').open('wb') as out:
            while block:=f.read(1024**2):
                guard()
                if shutil.disk_usage(folder).free<len(block)+1024**3:raise ValueError('Keep at least 1 GiB free disk space')
                out.write(block)
        path.with_suffix('.part').replace(path)
    elif not path.is_file():
        from app.network import download
        part=path.with_suffix('.part')
        download(source['url'],part,campaign.allowed_hosts,guard);part.replace(path)
    info=media.probe(path)
    if not info['width'] or not info['audio'] or not campaign.min_duration<=info['duration']<=7200:
        raise ValueError('Source needs video and audio, must fit campaign minimum, and cannot exceed two hours')
    digest=file_hash(path,guard)
    with db.connect() as c:
        if c.execute('SELECT 1 FROM sources WHERE campaign_id=? AND hash=? AND id!=?',(source['campaign_id'],digest,sid)).fetchone():
            raise ValueError('This source has already been imported for this campaign')
        c.execute("UPDATE sources SET path=?,hash=?,status='analyzing',data=? WHERE id=?",(str(path),digest,json.dumps(source['data']|info),sid))
        db.enqueue('analyze',sid,c)

def analyze(sid,guard):
    source=db.get('sources',sid);campaign,crow=campaign_guard(source['campaign_id']);folder=config.MEDIA/'work'/sid
    folder.mkdir(parents=True,exist_ok=True)
    if file_hash(source['path'],guard)!=source['hash']:raise ValueError('Source file changed; import it again')
    segments=media.transcript(source['path'],source['data'],folder,campaign.language,guard)
    (folder/'transcript.json').write_text(json.dumps(segments),encoding='utf-8')
    signal_file=folder/'signals.json'
    if signal_file.is_file():energies,scenes=json.loads(signal_file.read_text())
    else:
        energies,scenes=media.signals(source['path'],source['data'],folder,guard)
        signal_file.write_text(json.dumps([energies,scenes]))
    chosen=media.choose_highlights(segments,campaign.min_duration,campaign.max_duration,campaign.clips_per_source,energies,scenes)
    if not chosen:raise ValueError('No complete highlight fits the campaign duration; adjust the campaign or use different footage')
    with db.connect() as c:
        # One completed selection pass per campaign revision; retries preserve existing clips.
        if c.execute('SELECT 1 FROM clips WHERE source_id=? AND revision=?',(sid,crow['revision'])).fetchone():return
        for item in chosen:
            cid=str(uuid4());data=item|{'title':' '.join(item['text'].split()[:12])[:100],'layout':campaign.layout,'facecam':campaign.facecam,'reviewed':False}
            c.execute('INSERT INTO clips(id,campaign_id,source_id,revision,start,end,status,data,created) VALUES(?,?,?,?,?,?,?,?,?)',
                      (cid,source['campaign_id'],sid,crow['revision'],item['start'],item['end'],'queued',json.dumps(data),time.time()))
            db.enqueue('render',cid,c)
        c.execute("UPDATE sources SET status='ready' WHERE id=?",(sid,))

def render(cid,guard):
    clip=db.get('clips',cid);campaign,_=campaign_guard(clip['campaign_id'],clip['revision']);source=db.get('sources',clip['source_id'])
    if clip['path'] and clip['hash'] and Path(clip['path']).is_file() and file_hash(clip['path'],guard)==clip['hash']:return
    if file_hash(source['path'],guard)!=source['hash']:raise ValueError('Source file changed; import it again')
    folder=config.MEDIA/'clips'/cid;folder.mkdir(parents=True,exist_ok=True)
    segments=json.loads((config.MEDIA/'work'/source['id']/'transcript.json').read_text(encoding='utf-8'))
    output,report=media.render(source['path'],clip,campaign,segments,folder,guard)
    digest=file_hash(output,guard);data=clip['data']|{'quality':report}
    status='needs_attention' if data.get('uncertain') and not data.get('reviewed') else 'ready'
    with db.connect() as c:c.execute('UPDATE clips SET path=?,hash=?,status=?,data=? WHERE id=?',(str(output),digest,status,json.dumps(data),cid))
    if status=='ready':
        try:schedule(cid)
        except ValueError as e:db.event('Clip ready, scheduling needs attention: '+str(e),'attention')
    notify('Clip rendered'+(' — review needed' if status=='needs_attention' else ' and ready')+': '+data['title'])

def recover():
    # The worker holds an OS lock, so no live worker can be mistaken for a dead one.
    with db.connect() as c:
        c.execute("UPDATE jobs SET status=CASE WHEN attempts<3 THEN 'queued' ELSE 'failed' END,error='Recovered after worker exit' WHERE status='running'")
        sending=c.execute("SELECT id,data FROM publications WHERE status='sending'").fetchall()
        for row in sending:
            data=json.loads(row['data'])
            resumable=data.get('phase')=='upload' and bool(data.get('session_ref'))
            c.execute('UPDATE publications SET status=?,error=? WHERE id=?',('processing' if resumable else 'uncertain','Worker exited during platform write; session probe or owner reconciliation required',row['id']))

def tick():
    if db.paused():return False
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        job=c.execute("SELECT * FROM jobs WHERE status='queued' AND available<=? ORDER BY created LIMIT 1",(time.time(),)).fetchone()
        if job:
            c.execute("UPDATE jobs SET status='running',attempts=attempts+1,heartbeat=?,available=? WHERE id=?",(time.time(),time.time(),job['id']))
    if job:
        jid=job['id'];target=job['target'];last=0
        def guard():
            nonlocal last
            if db.paused():raise Paused('Automation paused')
            if time.monotonic()-last>2:
                with db.connect() as c:c.execute('UPDATE jobs SET heartbeat=? WHERE id=?',(time.time(),jid))
                last=time.monotonic()
            if job['kind'] in ('ingest','analyze'):campaign_guard(db.get('sources',target)['campaign_id'])
            elif job['kind']=='render':
                clip=db.get('clips',target);campaign_guard(clip['campaign_id'],clip['revision'])
        # ASR can run for a while without yielding segments; a separate heartbeat stays accurate.
        done=threading.Event()
        def heartbeat():
            while not done.wait(10):
                with db.connect() as c:c.execute('UPDATE jobs SET heartbeat=? WHERE id=?',(time.time(),jid))
        thread=threading.Thread(target=heartbeat,daemon=True);thread.start()
        try:
            if job['kind']=='discover':discovery.refresh()
            else:{'ingest':ingest,'analyze':analyze,'render':render}[job['kind']](target,guard)
            with db.connect() as c:c.execute("UPDATE jobs SET status='done',error=NULL WHERE id=?",(jid,))
        except Paused:
            with db.connect() as c:c.execute("UPDATE jobs SET status='queued',attempts=max(0,attempts-1),available=? WHERE id=?",(time.time()+2,jid))
        except Exception as e:
            message=str(e) if isinstance(e,ValueError) else type(e).__name__+'; inspect local configuration'
            with db.connect() as c:
                c.execute("UPDATE jobs SET status='failed',error=? WHERE id=?",(message[:500],jid))
                if job['kind'] in ('ingest','analyze'):c.execute("UPDATE sources SET status='needs_attention' WHERE id=?",(target,))
                if job['kind']=='render':c.execute("UPDATE clips SET status='needs_attention' WHERE id=?",(target,))
            db.event('Job needs attention: '+message,'attention')
        finally:done.set();thread.join(timeout=1)
        return True
    with db.connect() as c:
        publications=c.execute("SELECT * FROM publications WHERE status IN ('queued','processing') AND due<=? ORDER BY due LIMIT 20",(time.time(),)).fetchall()
    for row in publications:
        data=json.loads(row['data'])
        if data.get('next_step',0)>time.time():continue
        try:publishing.step(row['id'])
        except Exception as e:
            pub=db.get('publications',row['id']);ambiguous=pub['status']=='sending'
            resumable=pub['data'].get('phase')=='upload' and pub['data'].get('session_ref')
            retries=pub['data'].get('retries',0)
            if isinstance(e,publishing.ProviderError) and e.status in (0,429,500,502,503,504) and (not ambiguous or resumable) and retries<3:
                publishing.update(row['id'],'processing',retries=retries+1,next_step=time.time()+30*2**retries)
            else:
                message=str(e) if isinstance(e,ValueError) else type(e).__name__+'; reconnect or reconcile the upload'
                with db.connect() as c:c.execute('UPDATE publications SET status=?,error=? WHERE id=?',('uncertain' if ambiguous else 'needs_attention',message[:500],row['id']))
                db.event('Upload needs attention: '+message,'attention')
        return True
    return False

def maintenance():
    from app import inbox
    inbox.scan()
    with db.connect() as c:
        last=c.execute("SELECT value FROM settings WHERE key='discovery_checked'").fetchone()
        if not last or time.time()-float(last[0])>86400:
            db.enqueue('discover','public-directories',c)
            c.execute("INSERT INTO settings VALUES('discovery_checked',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(str(time.time()),))
    for pub in db.rows('publications'):
        if pub['status']=='published' and time.time()-pub['data'].get('metrics_checked',0)>86400:
            try:publishing.collect_metrics(pub['id'])
            except Exception:publishing.update(pub['id'],metrics_checked=time.time(),metrics_error='Metrics unavailable; check account permissions. Values remain unknown.')
            break

def main():
    db.init()
    try:
        with FileLock(str(config.DATA/'worker.lock'),timeout=0):
            from app import submission_bridge
            bridge=submission_bridge.start()
            recover();last=0
            db.event('Independent worker started')
            while True:
                with db.connect() as c:c.execute("INSERT INTO settings VALUES('worker_heartbeat',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(str(time.time()),))
                if not db.paused() and time.monotonic()-last>60:maintenance();last=time.monotonic()
                worked=tick()
                time.sleep(.5 if worked else 3)
    except Timeout:return

if __name__=='__main__':main()
