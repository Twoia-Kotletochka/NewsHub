import asyncio

from app import ai, events, feeds
from app.db import db, get, init, put, seal


def test_validation(monkeypatch):
    init()
    with db() as c:
        put(c, "ai_key", seal("test"))
        put(c, "ai", dict(ai.DEFAULT, model="fixture"))
        feeds.save(c, feeds.source({"url": "https://example.net/"}))
        f = c.execute("select * from feeds where url='https://example.net/'").fetchone()
        events.ingest(
            c,
            f,
            dict(
                url=f["url"],
                title="Example",
                body="Data",
                guid="id",
                published=None,
                modified=None,
            ),
        )
        id = c.execute("select max(id) from events").fetchone()[0]

    async def fake(*args):
        return {"choices": [{"message": {"content": "{}"}}]}

    monkeypatch.setattr(ai, "request", fake)
    asyncio.run(ai.summarize(id, "uk"))
    with db() as c:
        assert get(c, "cooldown") and not c.execute("select * from variants").fetchall()
        put(c, "cooldown", 0)
        put(c, "ai", dict(ai.DEFAULT, daily=0))
    asyncio.run(ai.summarize(id, "ru"))
    with db() as c:
        assert get(c, "ai_status") == "Лимит"
