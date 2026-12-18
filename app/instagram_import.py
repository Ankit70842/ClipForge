"""One-use loopback credential transfer to DPAPI; no token file or request logging."""
import html
import secrets
import time
from http.server import BaseHTTPRequestHandler,HTTPServer
from urllib.parse import parse_qs
from app import publishing

def receive(username,page_name,expires_at,port=8776):
    if expires_at<=time.time():raise ValueError('Use the actual future token expiry from Meta')
    csrf=secrets.token_urlsafe(32);outcome={}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def reply(self,code,text,kind='text/plain; charset=utf-8'):
            self.send_response(code)
            self.send_header('Content-Type',kind)
            self.send_header('Cache-Control','no-store')
            # no-referrer makes browsers send Origin:null for a form POST.
            # Preserve same-origin metadata so the strict Origin check succeeds.
            self.send_header('Referrer-Policy','same-origin')
            self.send_header('Content-Security-Policy',"default-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers();self.wfile.write(text.encode())
        def valid_host(self):return self.headers.get('Host')==f'127.0.0.1:{port}'
        def do_GET(self):
            if not self.valid_host() or self.path!='/connect':self.reply(404,'Not found');return
            self.reply(200,f'''<!doctype html><title>Clips credential import</title><h1>Connect {html.escape(username)}</h1><p>One-time local import. The token is encrypted with your Windows account.</p><form method="post" action="/connect"><input type="hidden" name="csrf" value="{csrf}"><label>Meta access token <input type="password" name="access_token" required autocomplete="off" spellcheck="false"></label><button type="submit">Verify and encrypt connection</button></form>''','text/html; charset=utf-8')
        def do_POST(self):
            if not self.valid_host() or self.path!='/connect' or self.headers.get('Origin')!=f'http://127.0.0.1:{port}':self.reply(403,'Local origin required');return
            try:length=int(self.headers.get('Content-Length','0'))
            except ValueError:self.reply(400,'Invalid request');return
            if not 1<=length<=32768:self.reply(413,'Invalid request size');return
            form=parse_qs(self.rfile.read(length).decode())
            if not secrets.compare_digest(form.get('csrf',[''])[0],csrf):self.reply(403,'Invalid local form');return
            try:
                account=publishing.instagram_connect({'access_token':form.get('access_token',[''])[0],'expected_username':username,'expected_page_name':page_name,'expires_at':expires_at})
                outcome['account']=account
                self.reply(200,'Instagram connection verified and encrypted. You can close this tab.')
            except Exception as error:
                message=str(error) if isinstance(error,ValueError) else type(error).__name__+'; inspect account authorization'
                outcome['error']=message
                self.reply(400,'Connection not saved: '+message)
    with HTTPServer(('127.0.0.1',port),Handler) as server:
        server.timeout=1
        print(f'One-time local credential receiver ready: http://127.0.0.1:{port}/connect',flush=True)
        deadline=time.monotonic()+600
        while not outcome and time.monotonic()<deadline:server.handle_request()
    if outcome.get('error'):raise ValueError(outcome['error'])
    if not outcome:raise ValueError('Local credential import timed out')
    return outcome['account']
