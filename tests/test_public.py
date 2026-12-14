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
