import asyncio
import json

import aiohttp
import pytest

from app import ai, events, feeds
from app.db import SCHEMA, db, get, init, now, put, seal
from app.selection import shortlist


def add_story(c, name, age=0):
    link = (
        f"https://example.org/{c.execute('select count(*) from feeds').fetchone()[0]}"
    )
    feeds.save(c, feeds.source(dict(url=link, name=name)))
    source = c.execute("select * from feeds where url=?", (link,)).fetchone()
    events.ingest(
        c,
        source,
        dict(
            url=link,
            title=name,
            body="Проверочный материал",
            published=now() - age,
            modified=None,
            guid=link,
        ),
    )
    return c.execute("select event from stories where url=?", (link,)).fetchone()[0]


def reply(ref):
    return dict(
        title="Открытие парка",
        body="В городе открыли новый парк для прогулок.",
        refs=[ref],
        topic="Общество",
        region="Мир",
        review=False,
    )


@pytest.mark.parametrize("status", ["Лимит", "401", "429"])
def test_upgrade_preserves_gateway_errors(status, monkeypatch):
    from cryptography.fernet import Fernet

    from app import db as storage

    storage.KEY.parent.mkdir()
    storage.KEY.write_bytes(Fernet.generate_key())
    until = now() + 600
    with db() as c:
        c.executescript(SCHEMA)
        put(c, "check", seal("NewsHub"))
        put(
            c,
            "ai",
            dict(
                ai.DEFAULT,
                daily=30,
                monthly=500,
                day_tokens=50000,
                month_tokens=600000,
                model="fixture",
            ),
        )
        put(c, "ai_key", seal("test"))
        put(c, "cooldown", until)
        put(c, "ai_status", status)
        c.executemany(
            "insert into usage(at,tokens,status) values(?,2000,'OK')", [(now(),)] * 501
        )
    init()
    with db() as c:
        assert get(c, "ai") == dict(ai.DEFAULT, model="fixture")
        assert ai.usage(c)[0] == (501, 1002000)
        assert get(c, "cooldown") == (0 if status == "Лимит" else until)
        eid = add_story(c, "first")

    async def fake(*args):
        assert "max_tokens" not in args[-1]
        return dict(
            model="chosen",
            usage=dict(total_tokens=57),
            choices=[dict(message=dict(content=json.dumps(reply(1))))],
        )

    monkeypatch.setattr(ai, "request", fake)
    asyncio.run(ai.summarize(eid, "ru"))
    with db() as c:
        if status == "Лимит":
            assert ai.usage(c)[0] == (502, 1002057)
            assert get(c, "ai_status") == "OK"
            assert any(r["model"] == "chosen" for r in ai.by_model(c))
        else:
            assert get(c, "ai_status") == status
            assert ai.usage(c)[0][0] == 501


@pytest.mark.parametrize("mixed", [False, True])
def test_paired_requests_are_isolated(mixed, monkeypatch):
    init()
    with db() as c:
        put(c, "ai", dict(ai.DEFAULT, enabled=True, model="fixture"))
        put(c, "ai_key", seal("test"))
        put(c, "ready", True)
        a = add_story(c, "parks")
        b = add_story(c, "museum")
        add_story(c, "obsolete", age=72000)
    assert set(shortlist(40)["ru"]) == {a, b}

    async def fake(*args):
        assert "max_tokens" not in args[-1]
        data = json.loads(args[-1]["messages"][1]["content"])
        assert len(data) == 2
        rows = [dict(reply(b), event=b), dict(reply(b if mixed else a), event=a)]
        return dict(
            choices=[dict(message=dict(content=json.dumps(dict(results=rows))))]
        )

    monkeypatch.setattr(ai, "request", fake)
    asyncio.run(ai.prepare())
    with db() as c:
        assert ai.usage(c)[0] == (1, 0)
        assert ai.by_model(c)[0]["events"] == 2
        variants = list(c.execute("select * from variants"))
        if mixed:
            assert not variants
            assert c.execute("select count(*) from ai_retry").fetchone()[0] == 2
            assert not get(c, "cooldown")
        else:
            assert len(variants) == 2
            assert all(json.loads(v["refs"]) == [v["event"]] for v in variants)


def test_gateway_backoff():
    init()
    with db() as c:
        start = now()
        error = aiohttp.ClientResponseError(
            None, (), status=429, headers={"Retry-After": "360"}
        )
        assert ai.record_error(c, [], error) == "429"
        assert get(c, "cooldown") >= start + 360
        assert (
            ai.record_error(c, [], aiohttp.ClientResponseError(None, (), status=401))
            == "401"
        )
        assert get(c, "cooldown") > now() + 86400


def test_grouping_keeps_different_places_and_plans_separate():
    init()
    with db() as c:
        add_story(c, "China earthquake 2026")
        add_story(c, "Землетрясение в Китае 2026")
        add_story(c, "Землетрус у Японії 2026")
        add_story(c, "Government approved charter 2026")
        add_story(c, "Government may approve charter 2026")
        assert c.execute("select count(*) from events").fetchone()[0] == 4


def test_timeout_does_not_hide_behind_connection_error():
    init()
    with db() as c:
        assert ai.record_error(c, [], TimeoutError()) == "Тайм-аут шлюза"
        assert get(c, "cooldown") > now()
        assert (
            ai.record_error(c, [], aiohttp.ClientConnectionError())
            == "Ошибка соединения"
        )


def test_translation_and_sensitive_topics():
    source = [{"id": 1, "title": "Анонс", "body": "Расписание матча"}]
    summary = ai.Summary(**reply(1))
    summary.title = "Матч сборной Угорщины"
    assert ai.review_reason(summary, source, "ru")
    summary.title = "Матч сборной Венгрии"
    assert not ai.review_reason(summary, source, "ru")
    for title in ["Ceasefire announced", "Режим прекращения огня", "Припинення вогню"]:
        assert events.RISK.search(title)


def test_translated_overlap_only_flags_for_editor():
    init()
    with db() as c:
        first = add_story(c, "announcement")
        second = add_story(c, "financing")
        c.execute("update stories set body='Объём финансирования 200 миллионов гривен'")
        a = ai.collect_article(c, first, "ru")
        b = ai.collect_article(c, second, "ru")
        body = (
            "Правительство направило более 200 миллионов гривен семьям ветеранов "
            "для получения компенсации на приобретение жилья до конца декабря."
        )
        left = ai.Summary(
            **dict(reply(first), title="Семьи получат выплаты", body=body)
        )
        right = ai.Summary(
            **dict(reply(second), title="Финансирование жилья", body=body)
        )
        ai.store_summary(c, a, left)
        assert ai.similar_summary(c, a, left) == 0
        assert ai.similar_summary(c, ai.collect_article(c, second, "uk"), right) == 0
        ai.store_summary(c, b, right)
        check = c.execute(
            "select related,reason from ai_checks where event=?", (second,)
        ).fetchone()
        assert tuple(check) == (first, "Возможный повтор")
        assert c.execute("select count(distinct event) from stories").fetchone()[0] == 2
        assert c.execute("select review from events where id=?", (second,)).fetchone()[
            0
        ]
        unrelated = ai.Summary(
            **dict(
                reply(second),
                title="Выплаты семьям",
                body="В декабре пройдёт встреча семей ветеранов по вопросу компенсации на приобретение городского жилья за 200 миллионов гривен.",
            )
        )
        assert not ai.similar_summary(c, b, unrelated)


@pytest.mark.parametrize("fixed", [True, False])
def test_automatic_repair_finishes_without_approval(fixed, monkeypatch):
    from app import publishing

    init()
    with db() as c:
        put(c, "ai", dict(ai.DEFAULT, enabled=True, model="fixture"))
        put(c, "ai_key", seal("test"))
        put(c, "ready", True)
        eid = add_story(c, "Парк")
        c.execute("update events set topic='IT'")
        c.execute("""update targets set rule=json_set(rule,'$.urgent',1)""")
    calls = []

    async def gateway(*args):
        calls.append(args[-1])
        data = reply(eid)
        if len(calls) == 1 or not fixed:
            data["body"] += " На открытие пришло 123 человека."
        return {"choices": [{"message": {"content": json.dumps(data)}}]}

    monkeypatch.setattr(ai, "request", gateway)
    asyncio.run(ai.prepare())
    with db() as c:
        assert not c.execute("select * from variants").fetchone()
        assert not c.execute("select * from cache").fetchone()
        assert c.execute("update ai_retry set due=0").rowcount == 1
    asyncio.run(ai.prepare())
    asyncio.run(publishing.cycle())
    asyncio.run(ai.prepare())
    assert len(calls) == 2 and "заново" in calls[1]["messages"][0]["content"]
    with db() as c:
        assert not c.execute("select * from ai_retry").fetchone()
        assert c.execute("select topic from events").fetchone()[0] == "IT"
        assert [j[0] for j in c.execute("select state from jobs")] == [
            "sent" if fixed else "skipped"
        ]
        assert c.execute("select count(*) from posts").fetchone()[0] == int(fixed)


def test_gateway_timeout_defers_only_affected_events(monkeypatch):
    init()
    clock = now()
    monkeypatch.setattr(ai, "now", lambda: clock)
    with db() as c:
        put(c, "ai_fail", 6)
        delayed = add_story(c, "ocean")
        ready = add_story(c, "mountains")
        item = ai.collect_article(c, delayed, "ru")
        ai.record_error(c, [item], TimeoutError())
        assert clock < get(c, "cooldown") <= clock + 45
        assert c.execute("select due from ai_retry").fetchone()[0] == clock + 180
    assert shortlist(40)["ru"] == [ready]
    with db() as c:
        exc = aiohttp.ClientResponseError(
            None, (), status=503, headers={"Retry-After": "600"}
        )
        ai.record_error(c, [item], exc)
        assert get(c, "cooldown") == clock + 600
        assert c.execute("select attempts from ai_retry").fetchone()[0] == 2


def test_source_check_skips_generation_but_retains_history():
    from app import moderation, publishing
    from app.db import rule

    init()
    with db() as c:
        put(c, "ready", True)
        blocked = add_story(c, "Опровержение")
        clean = add_story(c, "Концерт")
        c.execute("update events set review=1 where id=?", (blocked,))
        target = c.execute("select * from targets").fetchone()
        trial = publishing.select(c, target, rule(True), now(), True)
        skipped = next(e for e in trial if e["event"] == blocked)
        assert skipped["state"] == "skip" and "Исходный материал" in skipped["reason"]
        assert not c.execute("select 1 from jobs").fetchone()
    assert shortlist(40) == {"ru": [clean]}
    asyncio.run(publishing.cycle())
    asyncio.run(publishing.cycle())
    with db() as c:
        summary = moderation.queue(c, {"state": "skipped"}, "channels", 0)
        assert summary["job_total"] == 1
        assert summary["jobs"][0]["reason"] == skipped["reason"]
        assert summary["jobs"][0]["story"]["links"]
        assert not c.execute("select 1 from posts").fetchone()
        # A second target explicitly asking for review still needs the summary.
        c.execute(
            "insert into targets(name,chat,rule,active) values('Other','fixture',?,1)",
            (json.dumps(dict(rule(True), mode="review")),),
        )
    assert set(shortlist(40)["ru"]) == {clean, blocked}


def test_second_candidate_uses_topic_only_to_break_ties():
    init()
    with db() as c:
        first = add_story(c, "Экономика")
        recent = add_story(c, "Выставка", age=10)
        game = add_story(c, "Гонка", age=60)
        add_story(c, "Путешествие", age=120)
        c.execute("update events set region='Украина' where id=?", (first,))
        c.execute("update events set topic='Игры' where id=?", (game,))
    assert shortlist(40)["ru"] == [first, game]
    with db() as c:
        c.execute("update feeds set priority=1 where name='Выставка'")
    assert shortlist(40)["ru"] == [first, recent]
