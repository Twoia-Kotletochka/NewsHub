import json

import pytest
from fastapi import HTTPException

from app import reader
from app.db import db, init, now


def test_public():
    init()
    with db() as c:
        with pytest.raises(HTTPException):
            reader.detail(c, 321, "")
        issue = c.execute(
            "insert into issues(target,title,at,lang) values(1,'Title',?,'ru')",
            (now(),),
        ).lastrowid
        for i in range(3):
            c.execute(
                "insert into posts(event,issue,at,lang,topic,region,score,payload) values(321,?,?,'ru','World','EU',50,?)",
                (issue, now(), json.dumps(dict(title="Title", lang="ru", body=str(i)))),
            )
        assert len(reader.find(c, {})["items"]) == 1
        assert len(reader.detail(c, 321, "")["history"]) == 2
        assert reader.find(c, {}, True)["items"][0]["n"] == 3
        c.rollback()


def test_next_pages_keep_filters_and_whole_issues():
    from fastapi.testclient import TestClient

    from app.db import digest
    from app.main import app

    with TestClient(app, base_url="http://localhost") as client:
        with db() as c:
            c.execute(
                "insert into sessions values(?,?)", (digest("fixture"), now() + 60)
            )
            c.execute(
                "insert into feeds(name,family,state) values('Test','Test','off')"
            )
            for i in range(32):
                c.execute(
                    "insert into events(id,title,updated,topic,region,score) values(?, 'Test',?,'Science','EU',50)",
                    (i + 1, now()),
                )
                c.execute(
                    "insert into stories(feed,event,title) values(1,?,'Test')", (i + 1,)
                )
                if i % 2 == 0:
                    issue = c.execute(
                        "insert into issues(target,at,lang,title) values(1,?,'ru','Test')",
                        (now(),),
                    ).lastrowid
                payload = json.dumps(
                    dict(
                        title="Test",
                        body="Body",
                        lang="ru",
                        region="EU",
                        topic="Science",
                    )
                )
                c.execute(
                    "insert into posts(event,issue,at,lang,topic,region,score,payload) values(?,?,?,'ru','Science','EU',50,?)",
                    (i + 1, issue, now(), payload),
                )
        client.cookies.set("hub", "fixture")
        assert (
            "tab=feed&amp;region=EU&amp;page=1"
            in client.get("/admin?tab=feed&region=EU").text
        )
        assert "page=0" in client.get("/admin?tab=feed&page=1").text
        assert "region=EU&amp;cursor=15" in client.get("/?region=EU").text
        assert "limit=1&amp;cursor=32" in client.get("/archive?limit=1").text
        page = client.get("/api/v1/digests?limit=1&cursor=32").json()
        assert page["items"][0]["issue"] == 15 and page["items"][0]["n"] == 2


def test_issue_priority_pagination_and_saved_version():
    from xml.etree import ElementTree

    from fastapi.testclient import TestClient

    from app.db import digest
    from app.main import app

    with TestClient(app, base_url="http://localhost") as client:
        with db() as c:
            c.execute(
                "insert into sessions values(?,?)", (digest("fixture"), now() + 60)
            )
            for issue, scores in enumerate(((99,), (90, 75, 55, 55), (42,)), 1):
                c.execute(
                    "insert into issues(id,target,title,at,lang) values(?,1,'Test',?,'ru')",
                    (issue, now()),
                )
                for i, score in enumerate(scores):
                    event = issue * 10 + i
                    title = f"Новость {event}"
                    if issue == 3:
                        event = 23
                        title = "Обновлённая версия"
                    payload = dict(
                        title=title,
                        body="Текст",
                        lang="ru",
                        links=[],
                        score=score,
                        topic="IT",
                        region="Мир",
                    )
                    c.execute(
                        """insert into posts(event,issue,at,lang,topic,region,score,payload) values(?,?,?,'ru','IT','Мир',?,?)""",
                        (event, issue, now(), score, json.dumps(payload)),
                    )
            c.execute(
                "insert into issues(target,title,at,lang) values(1,'Hidden',?,'ru')",
                (now(),),
            )

        client.cookies.set("hub", "fixture")
        dashboard = client.get("/admin").text
        assert 'href="/?issue=3"' in dashboard and 'href="/?issue=4"' not in dashboard

        def pages(**params):
            ids = []
            for _ in range(10):
                result = client.get("/api/v1/news", params=dict(params, limit=2)).json()
                ids.extend(i["id"] for i in result["items"])
                if result["cursor"] is None:
                    return ids
                params["cursor"] = result["cursor"]
            pytest.fail("Cursor did not terminate")

        assert pages() == [23, 20, 21, 22, 10]
        assert pages(issue=2, topic="IT") == [20, 21, 23, 22]
        assert pages(importance=60) == [20, 21, 10]
        page = client.get("/?issue=2").text
        assert "Выпуск №2" in page and "Материалов 4" in page
        assert page.index("Новость 20") < page.index("Новость 22")
        assert "/news/23?lang=ru&amp;issue=2" in page
        assert "Новость 23" in client.get("/news/23?lang=ru&issue=2").text
        assert "Обновлённая версия" not in client.get("/news/23?issue=2").text
        assert client.get("/api/v1/news/23").json()["title"] == "Обновлённая версия"
        assert client.get("/api/v1/news/23?issue=2").json()["title"] == "Новость 23"
        assert client.get("/api/v1/news/23?issue=1").status_code == 404
        assert client.get("/?issue=4").status_code == 404
        xml = ElementTree.fromstring(client.get("/rss.xml").content)
        assert [x.text for x in xml.findall("channel/item/title")][:3] == [
            "Обновлённая версия",
            "Новость 20",
            "Новость 21",
        ]
