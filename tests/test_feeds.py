import pytest

from app import events, feeds
from app.db import db, init


def test_feed():
    init()
    with db() as c:
        for i, title in enumerate(
            [
                "Киев саммит энергетика 2026",
                "Київ саміт енергетика 2026",
                "Kyiv energy summit 2026",
                "Kyiv train station 2026",
                "Kyiv energy summit 2026 denied",
            ]
        ):
            link = f"https://example.org/{i}"
            feeds.save(
                c, feeds.source(dict(url=link, name=str(i), family=str(min(2, i))))
            )
            f = c.execute("select * from feeds where url=?", (link,)).fetchone()
            data = f'<rss version="2.0"><channel><item><title>{title}</title><link>{link}?utm_source=foo</link></item></channel></rss>'
            item = feeds.parse(data.encode(), link)[0]
            assert item["url"] == link
            assert events.ingest(c, f, item)
            assert not events.ingest(c, f, item)
    with db() as c:
        assert c.execute("select count(distinct event) from stories").fetchone()[0] == 2
        assert c.execute("select review from events order by id limit 1").fetchone()[0]
        assert events.ingest(
            c, f, dict(item, url=link + "/late", guid="late", published=100)
        )
    for u in [
        "http://[::1]/",
        "http://127.1/",
        "file:///a",
        "http://169.254.169.254",
        "http://localhost",
    ]:
        with pytest.raises(ValueError):
            feeds.url(u)
