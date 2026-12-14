from datetime import datetime
from zoneinfo import ZoneInfo

from app.db import rule
from app.publishing import decision


def test_selection():
    z = ZoneInfo("Europe/Kyiv")
    at = int(datetime(2026, 5, 4, 23, 15, tzinfo=z).timestamp())
    e = dict(
        score=55, title="Test", review=False, topic="World", region="EU", updated=at
    )
    r = rule()
    assert decision(rule(True), e, at, z)[0] == "queued"
    assert decision(r, e, at, z)[0] == "skip"
    e["score"] = 80
    assert decision(r, e, at, z)[2] > at
    e["score"] = 95
    assert decision(r, e, at, z)[2] > at
    r["interrupt"] = True
    assert decision(r, e, at, z)[2] == at
    e["review"] = True
    assert decision(r, e, at, z)[0] == "review"
    assert decision(r, e, at, z, True)[0] == "skip"
