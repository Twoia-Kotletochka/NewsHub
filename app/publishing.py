import json
import re
from datetime import datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from .db import db, get, log, now, put
from .events import score, significant, stories


def words(text):
    return {i.strip().casefold() for i in text.split(",") if i.strip()}


def read_rule(form, old):
    r = old.copy()
    for k, v in old.items():
        if isinstance(v, bool):
            r[k] = bool(form.get(k))
        elif isinstance(v, int):
            r[k] = int(form[k])
        else:
            r[k] = form[k].strip()[:500]
    if (
        r["mode"] not in ("auto", "review", "manual", "pause")
        or r["lang"] not in ("ru", "uk")
        or not (
            0 <= r["threshold"] <= 100
            and 0 <= r["urgent"] <= 100
            and 1 <= r["interval"] <= 1440
            and 0 <= r["limit"] <= 100
            and len(r.get("signature", "")) <= 120
        )
    ):
        raise ValueError()
    if any(
        slot.count("=") != 1 or not slot.split("=")[0].strip()
        for slot in words(r["slots"])
    ):
        raise ValueError()
    if r["quiet"] and (
        len(r["quiet"].split("-")) != 2 or len(set(r["quiet"].split("-"))) == 1
    ):
        raise ValueError()
    for t in (
        (r["quiet"].split("-") if r["quiet"] else [])
        + list(words(r["times"]))
        + [s.split("=")[1] for s in words(r["slots"])]
    ):
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t):
            raise ValueError()
    return r


def minute(value):
    h, m = value.split(":")
    return int(h) * 60 + int(m)


def in_quiet(period, current):
    if not period:
        return False
    start, end = map(minute, period.split("-"))
    return start <= current < end if start < end else current >= start or current < end


def quiet(r, at, zone):
    d = datetime.fromtimestamp(at, zone)
    return in_quiet(r["quiet"], d.hour * 60 + d.minute)


@lru_cache(maxsize=256)
def schedule(interval, times, period, themed):
    slots = (
        set(themed)
        if themed
        else set(range(0, 1440, interval)) | {minute(t) for t in words(times)}
    )
    available = [t for t in sorted(slots) if not in_quiet(period, t)]
    # If the entire schedule falls in quiet hours, release at the end of silence.
    return available or [minute(period.split("-")[1])]


def next_slot(r, after, zone, topic=""):
    themed = tuple(
        sorted(
            minute(t)
            for item in words(r["slots"])
            for key, _, t in [item.partition("=")]
            if key.strip() == topic.casefold()
        )
    )
    slots = schedule(r["interval"], r["times"], r["quiet"], themed)
    start = datetime.fromtimestamp(after, zone)
    for days in range(4):
        day = start.date() + timedelta(days=days)
        for value in slots:
            if not days and value <= start.hour * 60 + start.minute:
                continue
            # Pick the first occurrence in autumn. Round-trip skips a missing spring time.
            wall = datetime(
                day.year,
                day.month,
                day.day,
                value // 60,
                value % 60,
                tzinfo=zone,
                fold=0,
            )
            at = int(wall.timestamp())
            if at > after and datetime.fromtimestamp(at, zone) == wall:
                return at
    raise ValueError("Не найдено время выпуска")


def decision(r, e, at, zone, paused=False):
    if paused or r["mode"] == "pause":
        return "skip", "Пауза", 0
    if r["mode"] == "manual":
        return "skip", "Вручную", 0
    if e["score"] < r["threshold"]:
        return "skip", "Ниже порога", 0
    if at - e["updated"] > 86400:
        return "skip", "Устарело", 0
    for key in ("region", "topic"):
        allowed = words(r[key + "s"])
        if allowed and e[key].casefold() not in allowed:
            return "skip", "Фильтр", 0
    title = e["title"].casefold()
    if any(w in title for w in words(r["exclude"])) or (
        r["include"] and not any(w in title for w in words(r["include"]))
    ):
        return "skip", "Ключевые слова", 0
    urgent = e["score"] >= r["urgent"]
    instant = urgent and (r["interrupt"] or not quiet(r, at, zone))
    due = at if instant else next_slot(r, at - 60, zone, e["topic"])
    if r["mode"] == "review":
        return "review", "Нужно одобрение", due
    if e["review"]:
        return "skipped", "Не прошла автопроверка", at
    return "queued", "Срочно" if instant else "По расписанию", due


def snapshot(c, e, lang):
    v = c.execute(
        "select * from variants where event=? and version=? and lang=?",
        (e["id"], e["version"], lang),
    ).fetchone()
    rows = stories(c, e["id"])
    if not rows:
        return
    links = [
        dict(name=r["name"], url=r["url"])
        for r in rows
        if not v or r["id"] in json.loads(v["refs"])
    ]
    return dict(
        title=v["title"] if v else e["title"],
        body=v["body"] if v else "",
        region=e["region"],
        topic=e["topic"],
        score=e["score"],
        links=links[:5],
        lang=lang if v else rows[0]["lang"],
        version=e["version"],
        updated=False,
    )


def previous_delivery(c, target, event, lang):
    return c.execute(
        """select payload from jobs where event=? and target=? and lang=?
           and state in ('sent','sending') order by version desc limit 1""",
        (event, target, lang),
    ).fetchone()


def enqueue(c, target, e, r, state, due, payload, manual=False):
    previous = previous_delivery(c, target, e["id"], r["lang"])
    payload = dict(payload, updated=bool(previous))
    if previous and not manual and target != 1:
        before = json.loads(previous["payload"])
        if not significant(before, payload):
            return 0
    return c.execute(
        """insert or ignore into jobs(target,event,version,lang,state,due,payload,manual)
 values(?,?,?,?,?,?,?,?)""",
        (
            target,
            e["id"],
            e["version"],
            r["lang"],
            state,
            due,
            json.dumps(payload, ensure_ascii=False),
            manual,
        ),
    ).rowcount


def select(c, t, r, at, simulate=False):
    zone = ZoneInfo(get(c, "zone", "Europe/Kyiv"))
    paused = get(c, "paused", False)
    result = []
    if not simulate and not t["active"]:
        return result
    # A channel only receives events and source reports since its activation.
    # Before activation a preview can still use the full 24-hour sample.
    activated = t["active"] if t["chat"] else 0
    sql = """select * from events e where updated>? and exists(select 1 from stories where event=e.id
 and coalesce(published,received)>=?)"""
    args = [at - 86400, max(at - 86400, activated)]
    if activated:
        sql += " and e.created>=?"
        args.append(activated)
    needs_summary = t["chat"] or not get(c, "originals")
    if not simulate:
        sql += """ and not exists(select 1 from jobs where target=? and event=e.id and version=e.version and lang=?)"""
        args.extend((t["id"], r["lang"]))
        if needs_summary:
            # Automatic source checks can finish before a summary exists.
            sql += """ and ((e.review=1 and ?='auto') or exists(
                select 1 from variants where event=e.id and version=e.version and lang=?))"""
            args.extend((r["mode"], r["lang"]))
    sql += " order by score desc,updated desc"
    for row in c.execute(sql, args):
        e = dict(row)
        if e["updated"] > at:
            continue

        old = (
            simulate
            and c.execute(
                "select 1 from jobs where event=? and version=? and lang=? and target=?",
                (e["id"], e["version"], r["lang"], t["id"]),
            ).fetchone()
        )
        e["score"], _ = score(c, e["id"], at)
        state, reason, due = decision(r, e, at, zone, paused)
        if old:
            state, reason, due = "skip", "Уже учтено", 0
        if state == "skipped":
            check = c.execute(
                "select reason from ai_checks where event=? and version=? and lang=?",
                (e["id"], e["version"], r["lang"]),
            ).fetchone()
            if check and check["reason"]:
                reason = check["reason"]
        if simulate and not t["active"]:
            reason += " · цель выключена"
        if state != "skip":
            payload = snapshot(c, e, r["lang"])
            if not payload["body"]:
                if state == "skipped":
                    reason = "Исходный материал не прошёл автопроверку"
                    payload["skip_reason"] = reason
                elif needs_summary:
                    state, reason, due = "skip", "Нет сводки", 0
            if state != "skip" and t["chat"]:
                previous = previous_delivery(c, t["id"], e["id"], r["lang"])
                if previous and not significant(
                    json.loads(previous["payload"]), payload
                ):
                    state, reason, due = "skip", "Без существенных изменений", 0
            if not simulate and state != "skip":
                if enqueue(c, t["id"], e, r, state, due, payload):
                    log(c, "Отбор", f"{t['name']} · #{e['id']} · {reason}")
        if simulate:
            result.append(
                dict(
                    event=e["id"],
                    title=e["title"],
                    score=e["score"],
                    reason=reason,
                    due=0 if state == "skipped" else due,
                    state="skip" if state == "skipped" else state,
                )
            )
            if len(result) >= 100:
                break
    return result


def approve(c, id, accept):
    changed = c.execute(
        """update jobs set state=?,due=max(due,?),manual=1
        where id=? and state='review' and
        (?=0 or version=(select version from events where id=jobs.event))""",
        ("queued" if accept else "rejected", now(), id, accept),
    )
    if not changed.rowcount:
        raise ValueError()
    log(c, "Модерация", f"#{id} " + ("Одобрено" if accept else "Отклонено"))


def release(c, t, r, at):
    from .telegram import parts

    zone = ZoneInfo(get(c, "zone", "Europe/Kyiv"))
    if t["chat"] and t["last"] < t["active"]:
        c.execute(
            "update jobs set state='obsolete' where target=? and state in ('queued','review') and event in (select id from events where created<?) and manual=0",
            (t["id"], t["active"]),
        )
    if not t["active"] or get(c, "paused") or r["mode"] == "pause":
        return
    # Old automatic holds belong in history. Never publish a backlog on upgrade.
    if r["mode"] == "auto":
        archived = c.execute(
            "update jobs set state='skipped' where target=? and state='review' and manual=0",
            (t["id"],),
        ).rowcount
        if archived:
            log(
                c,
                "Автоматизация",
                f"{t['name']} · пропущено ранее отложенных материалов · {archived}",
            )
    blocked = "review" if r["mode"] == "review" else "skipped"
    jobs = []
    for j in c.execute(
        """select * from jobs where target=? and state='queued' and due<=?
 order by json_extract(payload,'$.score') desc,id""",
        (t["id"], at),
    ):
        p = json.loads(j["payload"])
        if at - j["due"] > 86400:
            c.execute("update jobs set state=? where id=?", (blocked, j["id"]))
            continue
        if not j["manual"]:
            current = c.execute(
                "select version,review,updated from events where id=?", (j["event"],)
            ).fetchone()
            if current["version"] != j["version"] or at - current["updated"] > 86400:
                c.execute("update jobs set state='obsolete' where id=?", (j["id"],))
                continue
            if current["review"] or r["mode"] == "review":
                c.execute("update jobs set state=? where id=?", (blocked, j["id"]))
                continue
        if not j["manual"] and r["mode"] != "auto":
            continue
        if quiet(r, at, zone) and not (p["score"] >= r["urgent"] and r["interrupt"]):
            continue
        if jobs and (
            jobs[0][0]["lang"] != j["lang"] or jobs[0][1].get("draft") != p.get("draft")
        ):
            continue
        if (
            r["limit"]
            and t["last"]
            and j["due"] <= t["last"]
            and not j["manual"]
            and p["score"] < r["urgent"]
        ):
            c.execute(
                "update jobs set due=? where id=?",
                (next_slot(r, at, zone, p["topic"]), j["id"]),
            )
            continue
        if r["limit"] and len(jobs) >= r["limit"] and not j["manual"]:
            c.execute(
                "update jobs set due=? where id=?",
                (next_slot(r, at, zone, p["topic"]), j["id"]),
            )
            continue
        jobs.append((j, p))
    if not jobs:
        return
    lang = jobs[0][0]["lang"]
    title = jobs[0][1].get("issue_title") or (
        "Дайджест" if len(jobs) > 1 else jobs[0][1]["title"]
    )
    issue = c.execute(
        "insert into issues(target,at,title,lang) values(?,?,?,?)",
        (t["id"], at, title, lang),
    ).lastrowid
    for j, p in jobs:
        if not t["chat"]:
            c.execute(
                "insert into posts(event,issue,at,lang,topic,region,score,payload) values(?,?,?,?,?,?,?,?)",
                (
                    j["event"],
                    issue,
                    at,
                    p["lang"],
                    p["topic"],
                    p["region"],
                    p["score"],
                    j["payload"],
                ),
            )
        c.execute(
            "update jobs set issue=?,state=? where id=?",
            (issue, "sending" if t["chat"] else "sent", j["id"]),
        )
    if t["chat"]:
        for part in parts(
            jobs,
            datetime.fromtimestamp(at, zone),
            get(c, "public", ""),
            r.get("signature", ""),
        ):
            c.execute(
                "insert into parts(issue,body,state,due) values(?,?,'pending',?)",
                (issue, part, at),
            )
    c.execute("update targets set last=? where id=?", (at, t["id"]))
    log(c, "Выпуск", f"{t['name']} · #{issue} · {len(jobs)}")


async def cycle():
    with db() as c:
        at = now()
        if get(c, "paused") or not get(c, "ready"):
            return
        for t in c.execute("select * from targets where active>0"):
            r = json.loads(t["rule"])
            if r["mode"] not in ("pause", "manual"):
                select(c, t, r, at)
            release(c, t, r, at)
        put(c, "last", at)
