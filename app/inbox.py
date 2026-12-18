"""Import completed files from explicitly configured campaign folders."""
import json
import time
from pathlib import Path
from app import db, service
from app.models import SourceImport


def configure(cid,folder,evidence):
    service.campaign_guard(cid)
    if len(evidence.strip())<10:raise ValueError('Source permission evidence is required')
    path=Path(folder).expanduser().resolve();path.mkdir(parents=True,exist_ok=True)
    value={'campaign_id':cid,'folder':str(path),'evidence':evidence,'files':{}}
    with db.connect() as c:
        c.execute('INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',('inbox:'+cid,json.dumps(value)))
    return {'inbox':str(path),'campaign_id':cid,'note':'Completed MP4/MOV/MKV/WebM files are imported once. Campaign and review guards still apply.'}


def scan():
    with db.connect() as c: rows=c.execute("SELECT key,value FROM settings WHERE key LIKE 'inbox:%'").fetchall()
    now=time.time()
    for row in rows:
        item=json.loads(row['value'])
        try:service.campaign_guard(item['campaign_id'])
        except ValueError:continue
        folder=Path(item['folder'])
        if not folder.is_dir():continue
        seen=item['files'];present=set()
        for path in sorted(folder.iterdir())[:200]:
            if not path.is_file() or path.suffix.lower() not in {'.mp4','.mov','.mkv','.webm'} or path.resolve().parent!=folder:continue
            present.add(path.name);stat=path.stat();fingerprint=[stat.st_size,stat.st_mtime_ns]
            previous=seen.get(path.name)
            if not previous or previous['fingerprint']!=fingerprint:
                seen[path.name]={'fingerprint':fingerprint,'stable_since':now};continue
            if previous.get('source_id') or now-previous['stable_since']<30 or stat.st_size==0:continue
            source=service.import_source(SourceImport(campaign_id=item['campaign_id'],path=str(path),evidence=item['evidence']))
            previous['source_id']=source['id']
            db.event('Inbox imported: '+path.name)
        item['files']={name:state for name,state in seen.items() if name in present}
        with db.connect() as c:c.execute('UPDATE settings SET value=? WHERE key=?',(json.dumps(item),row['key']))
