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
    assert decision(r, e, at, z)[0] == "skipped"
    assert decision(dict(r, mode="review"), e, at, z)[0] == "review"
    assert decision(r, e, at, z, True)[0] == "skip"


def test_clock_changes_and_quiet_schedule():
    import pytest

    from app.admin import localtime
    from app.publishing import next_slot

    z = ZoneInfo("Europe/Kyiv")
    r = dict(rule(True), slots="Наука=03:30")
    with pytest.raises(ValueError):
        localtime("2026-03-29T03:30", z)
    spring = localtime("2026-03-29T02:00", z)
    assert next_slot(r, spring, z, "Наука") == localtime("2026-03-30T03:30", z)
    autumn = localtime("2026-10-25T02:35", z)
    first = next_slot(r, autumn, z, "Наука")
    assert first == localtime("2026-10-25T03:30", z)
    assert next_slot(r, first, z, "Наука") == localtime("2026-10-26T03:30", z)
    assert next_slot(dict(rule(), interval=1440), spring, z) == localtime(
        "2026-03-29T07:00", z
    )
