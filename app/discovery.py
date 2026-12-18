import hashlib
import json
import time
from html.parser import HTMLParser
from urllib.parse import urljoin,urlsplit
import httpx
from app import db
from app.network import public_url

SOURCES=[{'name':'Content Rewards','url':'https://contentrewards.com/','note':'Public directory; campaign acceptance and live terms require verification.'},
         {'name':'Plancks','url':'https://plancks.in/clippers','note':'Verify current eligibility, campaign terms and payout access.'},
         {'name':'Musubiclip','url':'https://musubiclip.com/','note':'Verify current eligibility, campaign terms and payout access.'},
         {'name':'ClipBuzz','url':'https://www.clipbuzz.ai/creators','note':'Verify current eligibility, campaign terms and payout access.'}]

class Links(HTMLParser):
    def __init__(self):super().__init__();self.href=None;self.label=[];self.links=[]
    def handle_starttag(self,tag,attrs):
        if tag=='a':self.href=dict(attrs).get('href');self.label=[]
    def handle_data(self,data):
        if self.href:self.label.append(data)
    def handle_endtag(self,tag):
        if tag=='a' and self.href:self.links.append((self.href,' '.join(self.label).strip()));self.href=None

def refresh():
    """Discover public campaign-shaped links, never infer live budget or acceptance."""
    for source in SOURCES:
        try:
            public_url(source['url']);parser=Links()
            with httpx.Client(timeout=15,follow_redirects=False,trust_env=False) as client:
                with client.stream('GET',source['url'],headers={'User-Agent':'Clips/1.0 (public campaign discovery)'}) as response:
                    if response.status_code!=200:raise ValueError('Public directory unavailable or requires login')
                    content=bytearray()
                    for chunk in response.iter_bytes():
                        content.extend(chunk)
                        if len(content)>2*1024**2:raise ValueError('Public directory exceeded response limit')
            parser.feed(content.decode(errors='replace'));found=0
            for href,title in parser.links[:300]:
                url=urljoin(source['url'],href);p=urlsplit(url)
                if p.hostname!=urlsplit(source['url']).hostname or not title or len(title)<5:continue
                if not any(x in p.path.lower() for x in ('/campaign/','/campaigns/','/rewards/')):continue
                if urlsplit(url).scheme!='https':continue
                lid=hashlib.sha256(url.encode()).hexdigest()[:24]
                with db.connect() as c:
                    c.execute('INSERT INTO leads VALUES(?,?,?,?,?,?) ON CONFLICT(url) DO UPDATE SET title=excluded.title,checked=excluded.checked',
                              (lid,url,title[:200],source['name'],time.time(),json.dumps({'verified':False,'note':'Public lead only. Import the actual brief and confirm eligibility, rights, budget and deadline.'})))
                found+=1
            db.event(f'{source["name"]}: {found} public campaign links found. Login-only offers need manual brief import.')
        except Exception:
            db.event(source['name']+': public discovery unavailable. Use the directory link and import an actual campaign brief.','attention')
