"""Loopback-only queue for the optional local Chrome submission helper.

This bridge never exposes social tokens or accepts arbitrary URLs/SQL. A separate
local pairing key only permits claiming pending public posts and recording receipts.
"""
import hmac
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from pathlib import Path
from app import config, db
from app.secrets import CredentialStore

PORT = 8777
ORIGIN = f'http://127.0.0.1:{PORT}'


def setting(key, default=None):
    with db.connect() as c:
        row = c.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
    return row[0] if row else default


def set_setting(key, value):
    with db.connect() as c:
        c.execute('INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, value))


def setup():
    db.init()
    store = CredentialStore(config.DATA/'credentials')
    ref = setting('submission_helper_key')
    if ref:
        key = store.read(ref)
    else:
        key = secrets.token_urlsafe(32)
        set_setting('submission_helper_key', store.write(key))
    # Only the unpacked extension receives this LIMITED local pairing key. Google
    # and Meta credentials remain DPAPI encrypted and are never sent to Chrome.
    folder = config.ROOT/'chrome-helper'
    (folder/'pairing.js').write_text('const CLIPS_PAIRING = '+json.dumps(key)+';\n', encoding='utf-8')
    set_setting('submission_helper_enabled', 'true')
    return {'helper_folder': str(folder), 'port': PORT, 'next': 'Load the local Chrome extension, then run worker --background. No Codex session is needed.'}


def claim():
    set_setting('submission_helper_heartbeat', str(time.time()))
    if db.paused() or setting('submission_helper_enabled') != 'true':
        return None
    now = time.time()
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        # A lost browser after a claim may already have submitted: never retry it.
        stale = c.execute("SELECT id,evidence FROM submissions WHERE status='automating'").fetchall()
        for row in stale:
            lease = json.loads(row['evidence'])
            if lease['expires'] < now:
                c.execute('UPDATE submissions SET status=?,evidence=?,updated=? WHERE id=?', ('needs_attention' if lease.get('verify_only') else 'uncertain','Browser helper stopped; verify the portal before any retry.', now, row['id']))
        rows = c.execute("SELECT s.*,p.url,p.status AS post_status,p.data AS post_data,cl.campaign_id,ca.data AS campaign_data,ca.status AS campaign_status,ca.revision,ca.approved_revision FROM submissions s JOIN publications p ON p.id=s.publication_id JOIN clips cl ON cl.id=p.clip_id JOIN campaigns ca ON ca.id=cl.campaign_id WHERE s.status IN ('pending','uncertain') ORDER BY s.deadline LIMIT 30").fetchall()
        for row in rows:
            campaign = json.loads(row['campaign_data'])
            page = urlsplit(campaign['url'])
            if page.scheme != 'https' or page.netloc != 'contentrewards.com' or not __import__('re').fullmatch(r'/c/campaigns/[a-f0-9-]{36}',page.path):
                continue
            if row['post_status'] != 'published' or row['campaign_status'] != 'active' or row['revision'] != row['approved_revision']:
                continue
            if not campaign.get('terms_checked') or now-campaign['terms_checked'] > 86400 or campaign.get('deadline',0) <= now:
                continue
            verify_only=row['status']=='uncertain'
            if not verify_only and (not row['deadline'] or row['deadline'] < now+90):
                c.execute("UPDATE submissions SET status='needs_attention',evidence=?,updated=? WHERE id=?", ('Less than 90 seconds remain for submission; use the portal immediately.',now,row['id']))
                continue
            post = urlsplit(row['url'] or '')
            if post.scheme != 'https' or post.netloc not in ('www.youtube.com','www.instagram.com'):
                continue
            nonce = secrets.token_urlsafe(24)
            lease = {'nonce': nonce, 'expires': now+180 if verify_only else min(now+180,row['deadline']), 'verify_only':verify_only}
            c.execute("UPDATE submissions SET status='automating',evidence=?,updated=? WHERE id=?", (json.dumps(lease),now,row['id']))
            return {'id': row['id'], 'nonce': nonce, 'campaign_url': campaign['url'], 'campaign_title':campaign.get('portal_title') or campaign.get('name',''), 'post_url': row['url'], 'deadline': row['deadline'], 'verify_only':verify_only}
    return None


def ready():
    """Only gate portal uploads when the owner enabled this submission helper."""
    return setting('submission_helper_enabled') != 'true' or time.time()-float(setting('submission_helper_heartbeat','0')) < 90


def finish(body):
    if set(body) != {'id','nonce','status','receipt'} or body['status'] not in ('submitted','needs_attention','uncertain'):
        raise ValueError('Invalid receipt')
    if not isinstance(body['receipt'],str) or not 10 <= len(body['receipt']) <= 2000:
        raise ValueError('A concrete browser receipt is required')
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        row=c.execute('SELECT status,evidence FROM submissions WHERE id=?',(body['id'],)).fetchone()
        if row and row['status']=='submitted' and body['status']=='submitted':
            return  # A lost acknowledgement can be repeated, never the post.
        if not row or row['status'] != 'automating':
            raise ValueError('Submission is not leased to a browser')
        lease=json.loads(row['evidence'])
        if not hmac.compare_digest(lease['nonce'],body['nonce']) or lease['expires'] < time.time():
            raise ValueError('Receipt lease expired or does not match')
        c.execute('UPDATE submissions SET status=?,evidence=?,updated=? WHERE id=?',(body['status'],body['receipt'],time.time(),body['id']))
    db.event('Campaign submission '+body['status']+': '+body['id'], 'info' if body['status']=='submitted' else 'attention')


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass

    def authorized(self):
        if self.headers.get('Host') != f'127.0.0.1:{PORT}': return False
        origin=self.headers.get('Origin','')
        if origin and not __import__('re').fullmatch(r'chrome-extension://[a-p]{32}',origin): return False
        return hmac.compare_digest(self.headers.get('Authorization',''), 'Bearer '+self.server.pairing_key)

    def send(self,status,body):
        data=json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type','application/json')
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',str(len(data)))
        self.end_headers(); self.wfile.write(data)

    def do_POST(self):
        if not self.authorized(): self.send(403,{'error':'Not paired'}); return
        if self.headers.get('Content-Type') != 'application/json': self.send(415,{}); return
        try:
            size=int(self.headers.get('Content-Length','0'))
            if not 0 < size <= 4096: raise ValueError('Invalid body length')
            body=json.loads(self.rfile.read(size))
            if self.path=='/claim' and body=={}: self.send(200,{'job':claim()})
            elif self.path=='/finish': finish(body); self.send(200,{'saved':True})
            else: self.send(404,{})
        except (ValueError,TypeError,KeyError): self.send(400,{'error':'Invalid request or receipt'})


def start():
    if setting('submission_helper_enabled') != 'true': return None
    ref=setting('submission_helper_key')
    if not ref: return None
    server=ThreadingHTTPServer(('127.0.0.1',PORT),Handler)
    server.pairing_key=CredentialStore(config.DATA/'credentials').read(ref)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    return server
