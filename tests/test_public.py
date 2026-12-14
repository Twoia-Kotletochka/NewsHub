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
