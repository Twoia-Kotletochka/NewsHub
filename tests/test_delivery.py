import asyncio
import json
from datetime import datetime

from app import telegram as tg
from app.db import db, init, now, put, rule


def test_send(monkeypatch):
    init()
    monkeypatch.setattr(tg, "allowed", lambda: True)
    with db() as c:
        assert (
            tg.command(
                c, {"from": {"id": 23}, "chat": {"type": "private"}, "text": "/pause"}
            )
            is None
        )
        put(c, "polling", True)
        for chat in ("1", "2"):
            id = c.execute(
                "insert into targets(chat,active,verified,rule) values(?,1,1,?)",
                (chat, json.dumps(dict(rule(), quiet=""))),
            ).lastrowid
            i = c.execute(
                "insert into issues(target,at) values(?,?)", (id, now())
            ).lastrowid
            c.execute(
                "insert into parts(issue,body,state,due) values(?,'test','pending',0)",
                (i,),
            )

    async def fake(method, **kw):
        if kw["chat_id"] == "1":
            raise TimeoutError()
        return dict(message_id=42)

    monkeypatch.setattr(tg, "call", fake)
    for _ in range(2):
        asyncio.run(tg.deliver())
    init()
    asyncio.run(tg.deliver())
    with db() as c:
        assert list(map(tuple, c.execute("select state,attempts from parts"))) == [
            ("unknown", 1),
            ("sent", 1),
        ]
    p = dict(title="<test>", body="&" * 600, region="EU", links=[], updated=False)
    parts = list(tg.parts([({"lang": "ru"}, p)] * 5, datetime.now(), ""))
    assert len(parts) == 5 and all(
        "<test>" not in x and tg.length(x) < 4096 for x in parts
    )


def test_activation_cutoff_quiet_hours_and_delivery_once(monkeypatch):
    from zoneinfo import ZoneInfo
    from app import publishing

    init()
    zone = ZoneInfo("Europe/Kyiv")
    activation = int(datetime(2026, 1, 5, 1, 50, tzinfo=zone).timestamp())
    morning = int(datetime(2026, 1, 5, 9, 0, tzinfo=zone).timestamp())
    at = activation + 60
    r = rule()
    with db() as c:
        put(c, "polling", True)
        channel = c.execute(
            "insert into targets(name,chat,active,verified,rule) values('Channel','test',?,?,?)",
            (activation, activation, json.dumps(r)),
        ).lastrowid
        t = c.execute("select * from targets where id=?", (channel,)).fetchone()
        c.executemany(
            "insert into feeds(name,family) values(?,?)",
            [(name, name) for name in ("A", "B", "C")],
        )
        # Old event with a fresh source, delayed import, and a new event.
        for i, (created, published) in enumerate(
            [(activation - 60, at), (at, activation - 60), (at, at)], 1
        ):
            c.execute(
                """insert into events(id,title,created,updated,topic,region,score)
                values(?, 'News',?,?,'IT','Мир',85)""",
                (i, created, at),
            )
            refs = []
            for feed in (1, 2, 3):
                refs.append(
                    c.execute(
                        """insert into stories(feed,event,published,received,url)
                    values(?,?,?,?,?)""",
                        (feed, i, published, at, f"https://example.org/{i}/{feed}"),
                    ).lastrowid
                )
            c.execute(
                "insert into variants values(?,1,'ru',?,?,?)",
                (i, f"Новость {i}", "Текст", json.dumps(refs)),
            )
        assert len(publishing.select(c, dict(t, active=0), r, at, True)) == 3
        preview = publishing.select(c, t, r, at, True)
        assert [(x["event"], x["due"]) for x in preview] == [(3, morning)]
        assert not c.execute("select 1 from jobs").fetchone()
        publishing.select(c, t, r, at)
        publishing.release(c, t, r, at)
        assert list(map(tuple, c.execute("select event,due,state from jobs"))) == [
            (3, morning, "queued")
        ]
        assert not c.execute("select 1 from parts").fetchone()
        publishing.release(c, t, r, morning)
    calls = []

    async def send(method, **kw):
        calls.append((method, kw["chat_id"]))
        assert "Новость 3" in kw["text"]
        return dict(message_id=1)

    monkeypatch.setattr(tg, "allowed", lambda: True)
    monkeypatch.setattr(tg, "now", lambda: morning)
    monkeypatch.setattr(tg, "call", send)
    asyncio.run(tg.deliver())
    init()
    asyncio.run(tg.deliver())
    assert calls == [("sendMessage", "test")]
    with db() as c:
        assert c.execute("select state from jobs").fetchone()[0] == "sent"
        assert not c.execute("select 1 from posts").fetchone()
