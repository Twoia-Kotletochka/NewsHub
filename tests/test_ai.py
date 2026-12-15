import asyncio
import json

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
        assert (
            not get(c, "cooldown")
            and not c.execute("select * from variants").fetchall()
        )
        assert c.execute(
            "select due>unixepoch() from ai_retry where event=?", (id,)
        ).fetchone()[0]


def test_review_for_legacy_events(monkeypatch):
    init()
    with db() as c:
        put(c, "ai", dict(ai.DEFAULT, model="fixture"))
        put(c, "ai_key", seal("test"))
        feeds.save(c, feeds.source({"url": "https://example.org/"}))
        f = c.execute("select * from feeds").fetchone()
        events.ingest(
            c,
            f,
            dict(
                url=f["url"],
                title="Example",
                body="Original",
                guid="item",
                published=None,
                modified=None,
            ),
        )
        assert c.execute("select review from events").fetchone()[0] == 0
        c.execute("update events set review=null")

    async def fake(*args):
        data = dict(
            title="Test",
            body="Statement requiring verification.",
            refs=[1],
            topic="News",
            region="EU",
            review=True,
        )
        return {"choices": [{"message": {"content": json.dumps(data)}}]}

    monkeypatch.setattr(ai, "request", fake)
    asyncio.run(ai.summarize(1, "ru"))
    with db() as c:
        assert c.execute("select review from events").fetchone()[0] == 1
        c.execute("update events set review=null")
    init()
    with db() as c:
        assert c.execute("select review from events").fetchone()[0] == 1


def test_summary_flags_unconfirmed_numbers_and_repetition():
    src = [
        dict(id=1, title="Открыто 3 парка", body="На выходных вход свободный."),
        dict(id=2, title="4", body=""),
    ]
    summary = ai.Summary(
        title="Открыто 3 парка",
        body="На выходных вход в парки свободный.",
        refs=[1],
        review=False,
        topic="Новости",
        region="Мир",
    )
    assert not ai.review_reason(summary, src, "ru")
    summary.title = "Открыто 4 парка"
    assert ai.review_reason(summary, src, "ru")
    summary.title = "Открылись парки"
    summary.body = (
        "Также на выходных вход свободный. Также на выходных действуют скидки."
    )
    assert ai.review_reason(summary, src, "ru")


def test_translation_needs_review():
    sources = [dict(id=1, title="Заголовок", body="Текст")]
    summary = ai.Summary(
        title="Відкриття парку",
        body="У місті з’явилася нова зелена зона для прогулянок.",
        refs=[1],
        review=False,
        topic="Новости",
        region="Мир",
    )
    assert ai.review_reason(summary, sources, "ru")
    assert not ai.review_reason(summary, sources, "uk")
    summary.title = "Открытие парка"
    summary.body = "В городе открыли новый парк в в центре."
    assert ai.review_reason(summary, sources, "ru")


def test_language_is_explicit_in_each_event_and_retry():
    for lang, language in ai.OUTPUT_LANGUAGES.items():
        items = [ai.Article(i, 1, lang, [], {}, True) for i in (1, 2)]
        pair = ai.completion(ai.DEFAULT, items)
        payload = json.loads(pair["messages"][1]["content"])
        assert [p["output_language"] for p in payload] == [language, language]
        assert all("title, body, topic and region" in p["task"] for p in payload)
        items[0].retrying = True
        single = ai.completion(ai.DEFAULT, items[:1])
        assert json.loads(single["messages"][1]["content"]) == payload[0]
        assert ai.TRANSLATION_CHECK[lang] in payload[0]["task"]
