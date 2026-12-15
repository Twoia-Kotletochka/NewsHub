import pytest
from fastapi.testclient import TestClient

from app import ai, events, moderation, publishing
from app.db import db, digest, init, now, put, rule
from app.main import app


def test_risk_terms_do_not_match_inside_neutral_words():
    for title in (
        "Главы государств встретились в столице",
        "Поступление в государственный университет",
        "Результат проверки отрицательный",
        "Експерти спростили процедуру",
        "Рух відновлено всупереч прогнозам",
    ):
        assert not events.RISK.search(title)
    for title in (
        "Авиаудар по городу",
        "Государственный орган опроверг сообщение",
        "Відомство спростувало інформацію",
        "Ведомство отрицает обвинения",
        "ЗСУ повідомили про обстріл",
        "Обмен пленными",
        "Следствие по делу об убийстве",
    ):
        assert events.RISK.search(title)


def test_title_match_respects_localities_and_shared_language():
    init()
    story = ai.Summary(
        title="График отключения электричества на завтра в Волынской области",
        body="На территории области действуют временные ограничения потребления электричества для жителей городов и населенных пунктов.",
        topic="Общество",
        region="Украина",
        refs=[1],
        review=False,
    )
    with db() as c:
        c.execute("insert into events(id,version,updated) values(1,1,?)", (now(),))
        c.execute(
            "insert into variants values(1,1,'ru',?,?,'[1]')",
            (story.title, story.body),
        )
        item = ai.Article(2, 1, "ru", [], {}, False)
        story.title = story.title.replace("Волынской", "Хмельницкой")
        assert not ai.similar_summary(c, item, story)
        story.title = story.title.replace("Хмельницкой", "Волынской")
        assert ai.similar_summary(c, item, story) == 1
        story.region = "Кiev"
        assert ai.review_reason(story, [], "ru") == "Смешение языков"


def populate(c, n):
    for i in range(1, n + 1):
        c.execute(
            "insert into events(id,title,version,updated) values(?,?,1,?)",
            (i, f"Парк {i}", now()),
        )
        c.execute(
            "insert into ai_checks values(?,1,'ru','Возможный повтор',?)", (i, i - 1)
        )
        publishing.enqueue(
            c,
            1,
            {"id": i, "version": 1},
            rule(True),
            "review",
            now(),
            {
                "title": f"Открытие парка {i}",
                "body": "Программа праздника",
                "links": [],
            },
        )


def test_queue_filters_and_decision_preserve_context():
    base = "http://localhost"
    with TestClient(app, base_url=base, headers={"Origin": base}) as client:
        with db() as c:
            put(c, "paused", True)
            c.execute(
                "insert into sessions values(?,?)", (digest("session"), now() + 60)
            )
            populate(c, 26)
            assert (
                moderation.queue(c, {"search": "ПРОГРАММА"}, "channels", 0)["job_total"]
                == 26
            )
            assert not moderation.queue(c, {"target": "2"}, "channels", 0)["jobs"]
            assert not moderation.queue(c, {"reason": "Пусто"}, "channels", 0)["jobs"]
        client.cookies.set("hub", "session")
        params = {
            "tab": "channels",
            "state": "review",
            "reason": "Возможный повтор",
            "search": "парк",
            "target": "1",
        }
        page = client.get("/admin", params=params)
        assert page.text.count('class="line queue-item"') == 25
        assert "Сравнить с событием #25" in page.text
        assert "Далее →" in page.text
        params["page"] = "1"
        decided = client.post(
            "/admin",
            params=params,
            data={"tab": "channels", "action": "approve", "id": 1},
        )
        assert all(decided.url.params[k] == v for k, v in params.items())
        assert "Одобрено" in decided.text
        assert "Далее →" not in decided.text
        with db() as c:
            assert (
                c.execute("select state from jobs where id=1").fetchone()[0] == "queued"
            )
            with pytest.raises(ValueError):
                publishing.approve(c, 1, True)


def test_revised_manual_item_requires_new_version_before_approval():
    init()
    with db() as c:
        populate(c, 1)
        c.execute("update jobs set manual=1")
        events.revise(c, 1)
        job = moderation.queue(c, {}, "channels", 0)["jobs"][0]
        assert job["reason"] == "Материалы обновились"
        with pytest.raises(ValueError):
            publishing.approve(c, 1, True)
        publishing.approve(c, 1, False)
        assert c.execute("select state from jobs").fetchone()[0] == "rejected"
