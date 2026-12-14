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
