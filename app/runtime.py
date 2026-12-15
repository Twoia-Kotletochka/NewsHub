import asyncio

from . import ai, feeds, publishing, telegram
from .db import backup, db, get, log, now, put


async def maintain():
    with db() as c:
        if now() - get(c, "backup", 0) >= 86400:
            backup(c)
            put(c, "backup", now())
        c.execute("delete from sessions where expires<?", (now(),))


async def run(job, delay):
    while True:
        try:
            with db() as c:
                pause = get(c, "paused")
            if job in (telegram.polling, maintain) or not pause:
                await job()
        except Exception as e:
            with db() as c:
                log(c, job.__name__, type(e).__name__)
        await asyncio.sleep(delay)


def workers():
    with db() as c:
        put(c, "polling", False)
        c.execute("update usage set status='Прервано' where status='Запрос'")
    return [
        lambda j=j, d=d: run(j, d)
        for j, d in [
            (feeds.collect, 10),
            (publishing.cycle, 20),
            (ai.prepare, 30),
            (telegram.polling, 2),
            (telegram.deliver, 4),
            (maintain, 3600),
        ]
    ]
