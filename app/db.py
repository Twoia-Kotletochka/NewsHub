import json
import os
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from cryptography.fernet import Fernet

ROOT = Path(os.getenv("NEWSHUB_DATA", "/data"))
KEY = Path(os.getenv("NEWSHUB_KEYS", "/keys")) / "master"
FILE = ROOT / "hub.db"


def now():
    return int(time.time())


SCHEMA = """
CREATE TABLE config(k TEXT PRIMARY KEY,v TEXT NOT NULL);
CREATE TABLE sessions(id TEXT PRIMARY KEY,expires INTEGER);
CREATE TABLE log(id INTEGER PRIMARY KEY,at INTEGER,kind TEXT,message TEXT);
CREATE TABLE feeds(
 id INTEGER PRIMARY KEY, url TEXT UNIQUE, name TEXT,family TEXT,country TEXT,region TEXT,topic TEXT,lang TEXT,
 priority INTEGER DEFAULT 0,minutes INTEGER DEFAULT 15,state TEXT DEFAULT 'on',etag TEXT,modified TEXT,
 due INTEGER DEFAULT 0,success INTEGER,count INTEGER DEFAULT 0,fresh INTEGER DEFAULT 0,failures INTEGER DEFAULT 0,error TEXT);
CREATE INDEX poll ON feeds(state,due);
CREATE TABLE events(id INTEGER PRIMARY KEY,title TEXT,topic TEXT,region TEXT,created INTEGER,updated INTEGER,happened INTEGER,
 score INTEGER,reason TEXT,review INTEGER DEFAULT 0,version INTEGER DEFAULT 1,saved INTEGER DEFAULT 0,terms TEXT);
CREATE INDEX recent ON events(updated DESC);
CREATE TABLE keywords(word TEXT,event INTEGER REFERENCES events,PRIMARY KEY(word,event));
CREATE TABLE stories(id INTEGER PRIMARY KEY,feed INTEGER REFERENCES feeds,event INTEGER REFERENCES events,
 guid TEXT,url TEXT UNIQUE,title TEXT,body TEXT,lang TEXT,published INTEGER,modified INTEGER,received INTEGER,
 fingerprint TEXT UNIQUE, UNIQUE(feed,guid));
CREATE INDEX related ON stories(event);
CREATE INDEX received ON stories(received);
CREATE TABLE revisions(id INTEGER PRIMARY KEY,story INTEGER REFERENCES stories,at INTEGER,title TEXT,body TEXT);
CREATE TABLE variants(event INTEGER REFERENCES events,version INTEGER,lang TEXT,title TEXT,body TEXT,refs TEXT,
 PRIMARY KEY(event,version,lang));
CREATE TABLE usage(id INTEGER PRIMARY KEY,at INTEGER,tokens INTEGER,status TEXT);
CREATE TABLE cache(hash TEXT PRIMARY KEY,result TEXT);
CREATE TABLE targets(id INTEGER PRIMARY KEY,name TEXT,chat TEXT UNIQUE,rule TEXT,verified INTEGER DEFAULT 0,
 active INTEGER DEFAULT 0,last INTEGER DEFAULT 0);
CREATE TABLE drafts(id INTEGER PRIMARY KEY,title TEXT,body TEXT,lang TEXT,items TEXT,targets TEXT,updated INTEGER);
CREATE TABLE jobs(id INTEGER PRIMARY KEY,target INTEGER REFERENCES targets,event INTEGER REFERENCES events,
 version INTEGER,lang TEXT,state TEXT,due INTEGER,payload TEXT,issue INTEGER,manual INTEGER DEFAULT 0,
 UNIQUE(target,event,version,lang));
CREATE INDEX pending ON jobs(state,due);
CREATE TABLE issues(id INTEGER PRIMARY KEY,target INTEGER REFERENCES targets,at INTEGER,title TEXT,lang TEXT);
CREATE TABLE parts(id INTEGER PRIMARY KEY,issue INTEGER REFERENCES issues,body TEXT,state TEXT,due INTEGER,
 attempts INTEGER DEFAULT 0,message_id INTEGER,error TEXT);
CREATE TABLE posts(id INTEGER PRIMARY KEY,event INTEGER,issue INTEGER REFERENCES issues,at INTEGER,
 lang TEXT,topic TEXT,region TEXT,score INTEGER,payload TEXT);
CREATE INDEX history ON posts(event,lang,id);
PRAGMA user_version=1;
"""


def rule(site=False):
    return dict(
        mode="auto",
        threshold=40 if site else 75,
        interval=15 if site else 180,
        limit=0 if site else 10,
        urgent=90,
        quiet="" if site else "23:00-07:00",
        interrupt=False,
        lang="ru",
        times="",
        topics="",
        regions="",
        include="",
        exclude="",
        slots="",
    )


@contextmanager
def db():
    with closing(sqlite3.connect(FILE, timeout=5)) as c:
        c.row_factory = sqlite3.Row
        c.execute("pragma foreign_keys=ON")
        c.execute("pragma busy_timeout=5000")
        with c:
            yield c


def backup(c):
    folder = ROOT / "backups"
    folder.mkdir(exist_ok=True)
    path = (
        folder
        / f"v{c.execute('pragma user_version').fetchone()[0]}-{time.time_ns()}.db"
    )
    with closing(sqlite3.connect(path)) as out:
        c.backup(out)
        if out.execute("pragma integrity_check").fetchone()[0] != "ok":
            raise ValueError("Целостность копии нарушена")
    for old in sorted(folder.glob("v*.db"), key=lambda p: p.stat().st_mtime)[:-7]:
        old.unlink()
    return path


def migrate_gateway_usage(c):
    """Remove local budgets without resetting provider backoff or usage history."""
    cfg = get(c, "ai")
    if cfg is not None:
        for key in ("daily", "monthly", "day_tokens", "month_tokens"):
            cfg.pop(key, None)
        put(c, "ai", cfg)
    if get(c, "ai_status") == "Лимит":
        put(c, "cooldown", 0)
        put(c, "ai_status", "Готов к работе")
    c.execute("alter table usage add column model TEXT")
    c.execute("alter table usage add column batch INTEGER NOT NULL DEFAULT 1")
    c.execute("create index usage_time on usage(at)")
    c.execute("""create table ai_retry(
        event INTEGER references events, version INTEGER, lang TEXT,
        attempts INTEGER, due INTEGER, primary key(event,version,lang))""")
    c.execute("""create table ai_checks(
        event INTEGER references events, version INTEGER, lang TEXT,
        reason TEXT, related INTEGER, primary key(event,version,lang))""")
    c.execute("pragma user_version=2")


def init():
    os.umask(0o077)
    ROOT.mkdir(exist_ok=True)
    KEY.parent.mkdir(exist_ok=True)
    if not KEY.exists():
        if FILE.exists() and FILE.stat().st_size:
            raise RuntimeError("Нет мастер-ключа")
        KEY.write_bytes(Fernet.generate_key())
    with db() as c:
        c.execute("pragma journal_mode=WAL")
        version = c.execute("pragma user_version").fetchone()[0]
        if version > 2:
            raise RuntimeError("Требуется новая версия")
        if version < 1:
            if c.execute("select count(*) from sqlite_master").fetchone()[0]:
                backup(c)
            c.executescript("BEGIN;" + SCHEMA)
            c.execute(
                "insert into targets(name,rule,active) values('Сайт',?,?)",
                (json.dumps(rule(True)), now()),
            )
            put(c, "check", seal("NewsHub"))
        if reveal(get(c, "check")) != "NewsHub":
            raise ValueError("Неверный ключ")
        if version < 2:
            if version == 1:
                backup(c)
                c.execute("BEGIN IMMEDIATE")
            migrate_gateway_usage(c)
        # A legacy NULL could mask an AI review request. Hold prepared drafts for review.
        c.execute("""
            update events set review=exists(
              select 1 from variants v where v.event=events.id and v.version=events.version
            ) where review is null
        """)
        c.execute(
            "update parts set state='unknown',error='Перезапуск при отправке' where state='sending'"
        )


def get(c, k, default=None):
    r = c.execute("select v from config where k=?", (k,)).fetchone()
    return json.loads(r[0]) if r else default


def put(c, k, v):
    c.execute(
        "insert or replace into config values(?,?)",
        (k, json.dumps(v, ensure_ascii=False)),
    )


def log(c, kind, text):
    c.execute("insert into log(at,kind,message) values(?,?,?)", (now(), kind, text))
    c.execute("delete from log where id<=last_insert_rowid()-5000")


def seal(value):
    return Fernet(KEY.read_bytes()).encrypt(value.encode()).decode()


def reveal(value):
    return Fernet(KEY.read_bytes()).decrypt(value).decode() if value else ""


def digest(value):
    import hashlib

    return hashlib.sha256(value.encode()).hexdigest()


def code(c, reset=False):
    if get(c, "password") and not reset:
        raise ValueError("Владелец уже создан")
    token = secrets.token_urlsafe(12)
    put(c, "code", [digest(token), now() + 600])
    return token
