import json
import sqlite3
import time
from contextlib import contextmanager
from uuid import uuid4
from app import config

SCHEMA = '''
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS campaigns(id TEXT PRIMARY KEY,revision INTEGER NOT NULL DEFAULT 1,status TEXT NOT NULL DEFAULT 'draft',data TEXT NOT NULL,approved_revision INTEGER,created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sources(id TEXT PRIMARY KEY,campaign_id TEXT NOT NULL REFERENCES campaigns(id),name TEXT NOT NULL,path TEXT,hash TEXT,url TEXT,status TEXT NOT NULL,data TEXT NOT NULL DEFAULT '{}',created REAL NOT NULL,UNIQUE(campaign_id,hash));
CREATE TABLE IF NOT EXISTS clips(id TEXT PRIMARY KEY,campaign_id TEXT NOT NULL REFERENCES campaigns(id),source_id TEXT NOT NULL REFERENCES sources(id),revision INTEGER NOT NULL,start REAL NOT NULL,end REAL NOT NULL,status TEXT NOT NULL,data TEXT NOT NULL,path TEXT,hash TEXT,created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS accounts(id TEXT PRIMARY KEY,platform TEXT NOT NULL,target TEXT NOT NULL,name TEXT NOT NULL,secret_ref TEXT NOT NULL,data TEXT NOT NULL,created REAL NOT NULL,UNIQUE(platform,target));
CREATE TABLE IF NOT EXISTS publications(id TEXT PRIMARY KEY,clip_id TEXT NOT NULL REFERENCES clips(id),account_id TEXT NOT NULL REFERENCES accounts(id),revision INTEGER NOT NULL,status TEXT NOT NULL,due REAL NOT NULL,external_id TEXT,url TEXT,data TEXT NOT NULL DEFAULT '{}',error TEXT,created REAL NOT NULL,UNIQUE(clip_id,account_id));
CREATE TABLE IF NOT EXISTS submissions(id TEXT PRIMARY KEY,publication_id TEXT NOT NULL UNIQUE REFERENCES publications(id),status TEXT NOT NULL DEFAULT 'pending',deadline REAL,evidence TEXT NOT NULL DEFAULT '',updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,kind TEXT NOT NULL,target TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'queued',attempts INTEGER NOT NULL DEFAULT 0,available REAL NOT NULL,heartbeat REAL,error TEXT,created REAL NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS active_job ON jobs(kind,target) WHERE status IN ('queued','running');
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,level TEXT NOT NULL,message TEXT NOT NULL,created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS ledger(id TEXT PRIMARY KEY,campaign_id TEXT NOT NULL REFERENCES campaigns(id),kind TEXT NOT NULL,currency TEXT NOT NULL,amount TEXT NOT NULL,evidence TEXT NOT NULL,created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS oauth(state TEXT PRIMARY KEY,secret_ref TEXT NOT NULL,expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS leads(id TEXT PRIMARY KEY,url TEXT NOT NULL UNIQUE,title TEXT NOT NULL,provider TEXT NOT NULL,checked REAL NOT NULL,data TEXT NOT NULL);
PRAGMA user_version=1;
'''

@contextmanager
def connect():
    c = sqlite3.connect(config.DB, timeout=20)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    try:
        yield c
        c.commit()
    except BaseException:
        c.rollback()
        raise
    finally:
        c.close()

def init():
    config.prepare()
    with connect() as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.executescript(SCHEMA)
        c.execute("INSERT OR IGNORE INTO settings VALUES('paused','false')")

def rows(table):
    assert table in {'campaigns','sources','clips','accounts','publications','submissions','jobs','events','ledger','leads'}
    with connect() as c:
        return [decode(dict(r)) for r in c.execute(f'SELECT * FROM {table} ORDER BY rowid DESC LIMIT 500')]

def decode(row):
    if row and 'data' in row:
        row['data'] = json.loads(row['data'])
    return row

def get(table, key):
    assert table in {'campaigns','sources','clips','accounts','publications','jobs','submissions'}
    with connect() as c:
        row = c.execute(f'SELECT * FROM {table} WHERE id=?', (key,)).fetchone()
    if not row:
        raise ValueError('Record not found')
    return decode(dict(row))

def enqueue(kind, target, c=None):
    if c is None:
        with connect() as conn:
            return enqueue(kind, target, conn)
    jid = str(uuid4())
    c.execute('INSERT OR IGNORE INTO jobs(id,kind,target,available,created) VALUES(?,?,?,?,?)', (jid,kind,target,time.time(),time.time()))
    return c.execute("SELECT id FROM jobs WHERE kind=? AND target=? AND status IN ('queued','running')", (kind,target)).fetchone()[0]

def event(message, level='info'):
    with connect() as c:
        c.execute('INSERT INTO events(level,message,created) VALUES(?,?,?)', (level,message[:1000],time.time()))
        c.execute('DELETE FROM events WHERE id NOT IN (SELECT id FROM events ORDER BY id DESC LIMIT 500)')

def paused():
    with connect() as c:
        return c.execute("SELECT value FROM settings WHERE key='paused'").fetchone()[0] == 'true'
