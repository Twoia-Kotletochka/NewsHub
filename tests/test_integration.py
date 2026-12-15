import asyncio
import json
import os
import subprocess
import sys

from app import ai, events, feeds, publishing, reader, telegram
from app import db as storage
from app.db import backup, db, init, now, put, rule


def test_release_and_restore(monkeypatch, tmp_path):
    init()
    with db() as c:
        text = b"name,url\nX,https://example.org/feed\nY,https://example.org/feed"
        rows = feeds.catalog(c, text)
        assert rows[1]["error"]
        feeds.save(c, rows[0])
        assert feeds.catalog(c, feeds.export(c, "opml"))[0]["error"]
        f = c.execute("select * from feeds").fetchone()
        events.ingest(
            c,
            f,
            dict(
                url="https://example.org/1",
                title="First",
                body="Some words",
                published=now(),
                modified=None,
                guid="item",
            ),
        )
        put(c, "ready", True)
        put(c, "ai", dict(ai.DEFAULT, model="test-model"))
        put(c, "ai_key", storage.seal("temporary"))

    async def fake(*args):
        source = dict(
            title="Заголовок события",
            body="В городе появился новый парк для прогулок.",
            topic="World",
            region="EU",
            refs=[1],
            review=False,
        )
        return dict(choices=[dict(message=dict(content=json.dumps(source)))])

    monkeypatch.setattr(ai, "request", fake)
    asyncio.run(ai.summarize(1, "ru"))
    asyncio.run(ai.summarize(1, "ru"))
    with db() as c:
        assert c.execute("select count(*) from usage").fetchone()[0] == 1
        t = c.execute("select * from targets").fetchone()
        r = dict(rule(True), interval=1)
        assert publishing.select(c, t, r, now(), True)
        assert c.execute("select count(*) from jobs").fetchone()[0] == 0
        publishing.select(c, t, r, now())
        publishing.release(c, t, r, now())
        publishing.release(c, t, r, now())
        assert len(reader.find(c, {})["items"]) == 1
    with db() as c:
        path = backup(c)
    target = tmp_path / "other"
    target.mkdir()
    subprocess.run(
        [sys.executable, "-m", "app.cli", "restore", str(path)],
        env=dict(
            os.environ, NEWSHUB_DATA=str(target), NEWSHUB_KEYS=str(storage.KEY.parent)
        ),
        check=True,
    )
    monkeypatch.setattr(storage, "FILE", target / "hub.db")
    init()
    with db() as c:
        assert reader.detail(c, 1, "ru")["title"] == "Заголовок события"


def test_retry(monkeypatch):
    init()
    with db() as c:
        put(c, "polling", True)
        c.execute(
            "insert into targets(chat,rule,active,verified) values('test',?,1,1)",
            (json.dumps(dict(rule(), quiet="")),),
        )
        c.execute("insert into issues(target,at) values(2,?)", (now(),))
        c.execute(
            "insert into parts(issue,body,state,due) values(1,'test','pending',0)"
        )

    async def limited(*a, **kw):
        raise telegram.Failure(429, 120)

    monkeypatch.setattr(telegram, "call", limited)
    monkeypatch.setattr(telegram, "allowed", lambda: True)
    at = now()
    asyncio.run(telegram.deliver())
    with db() as c:
        r = c.execute("select * from parts").fetchone()
        assert r["state"] == "pending" and r["due"] >= at + 120


def test_target_versions_and_verification():
    init()
    with db() as c:
        feeds.save(c, feeds.source({"url": "https://example.com/rss"}))
        f = c.execute("select * from feeds").fetchone()
        data = dict(
            url="https://example.com/update",
            title="Открылось 5 парков",
            body="В городе работают новые парки",
            published=now(),
            modified=None,
            guid="first",
        )
        events.ingest(c, f, data)
        event = c.execute("select * from events").fetchone()
        target = c.execute(
            "insert into targets(chat,active,rule) values('sample',1,?)",
            (json.dumps(rule()),),
        ).lastrowid
        payload = publishing.snapshot(c, event, "ru")
        publishing.enqueue(c, 1, event, rule(True), "sent", now(), payload)
        publishing.enqueue(c, target, event, rule(), "sent", now(), payload)
        sent = c.execute(
            "select payload from jobs where target=?", (target,)
        ).fetchone()[0]
        assert not json.loads(sent)["updated"]
        events.revise(c, event["id"])
        same = c.execute("select * from events").fetchone()
        assert not publishing.enqueue(c, target, same, rule(), "queued", now(), payload)
        events.ingest(c, f, dict(data, title="Открылось 6 парков"))
        changed = c.execute("select * from events").fetchone()
        assert changed["version"] == 3
        update = publishing.snapshot(c, changed, "ru")
        assert publishing.enqueue(c, target, changed, rule(), "queued", now(), update)
        queued = c.execute("select * from jobs where state='queued'").fetchone()
        assert json.loads(queued["payload"])["updated"]
        c.execute("update events set review=1")
        publishing.release(
            c,
            c.execute("select * from targets where id=?", (target,)).fetchone(),
            rule(),
            now(),
        )
        assert (
            c.execute("select state from jobs where id=?", (queued["id"],)).fetchone()[
                0
            ]
            == "skipped"
        )
        assert not c.execute("select * from parts").fetchall()


def test_automatic_mode_archives_holds_and_does_not_publish_backlog():
    init()
    with db() as c:
        put(c, "ready", True)
        at = now()
        c.execute(
            "insert into targets(name,chat,rule,active) values('Approval','fixture',?,1)",
            (json.dumps(dict(rule(), mode="review")),),
        )
        c.execute(
            "insert into events(created,updated,version,review) values(?,?,1,1)",
            (at, at),
        )
        for target in (1, 2):
            c.execute(
                """insert into jobs(target,event,version,lang,state,due,payload)
                         values(?,1,1,'ru','review',?,'{}')""",
                (target, at),
            )
        c.execute(
            """insert into jobs(target,event,version,lang,state,due,payload,manual)
                     values(1,1,1,'uk','queued',?,'{}',1)""",
            (at - 86401,),
        )
    for _ in range(2):
        asyncio.run(publishing.cycle())
    with db() as c:
        assert [r[0] for r in c.execute("select state from jobs order by id")] == [
            "skipped",
            "review",
            "skipped",
        ]
        assert not c.execute("select 1 from issues").fetchone()
        assert not c.execute("select 1 from parts").fetchone()
