"""Read-only views for the owner's dashboard and delivery settings."""

import html
import json
import re
from datetime import datetime

from . import publishing, telegram
from .db import get
from .moderation import REVIEW_REASON


def telegram_view(c, targets, at, zone):
    for target in targets:
        if not target["chat"]:
            continue
        target["check"] = get(c, f"tg_check:{target['id']}", {})
        r = target["rule"]
        target["quiet_now"] = publishing.quiet(r, at, zone)
        target["queue"] = c.execute(
            """select count(*) filter(where state='queued') queued,
                      min(due) filter(where state='queued') due,
                      count(*) filter(where state='review') review
               from jobs where target=?""",
            (target["id"],),
        ).fetchone()
        target["delivery"] = c.execute(
            """select coalesce(sum(p.attempts),0) attempts,
                      count(*) filter(where p.state='sent') sent,
                      count(*) filter(where p.state in ('pending','sending')) pending,
                      count(*) filter(where p.state in ('failed','unknown','expired')) errors
               from issues i join parts p on p.issue=i.id where i.target=?""",
            (target["id"],),
        ).fetchone()
        # Only published snapshots are used for the formatting preview.
        row = c.execute(
            "select event,payload,lang from posts where lang=? order by id desc limit 1",
            (r["lang"],),
        ).fetchone()
        if row:
            story = json.loads(row["payload"])
            story.setdefault("updated", False)
            story.setdefault("links", [])
            messages = telegram.parts(
                [(row, story)],
                datetime.fromtimestamp(at, zone),
                get(c, "public", ""),
                r.get("signature", ""),
            )
            target["sample"] = [
                html.unescape(re.sub("<[^>]*>", "", msg)) for msg in messages
            ]
    return dict(
        bot_check=get(c, "bot_check", {}),
        polling=get(c, "polling", False),
        poll_error=get(c, "poll_error", ""),
        retry_at=get(c, "tg_until", 0),
        commands=telegram.COMMANDS,
        chat_types={
            "private": "Личный чат",
            "channel": "Канал",
            "group": "Группа",
            "supergroup": "Супергруппа",
        },
    )


def schedule(c, targets, at, zone):
    for t in targets:
        r = t["rule"]
        t["slots"] = []
        if r["mode"] in ("auto", "review"):
            topics = {"": ""}
            for item in r["slots"].split(","):
                name = item.partition("=")[0].strip()
                topics.setdefault(name.casefold(), name)
            for topic in topics.values():
                due = at
                times = []
                for _ in range(3):
                    due = publishing.next_slot(r, due, zone, topic)
                    times.append(due)
                t["slots"].append((topic or "Основной график", times))
        t["pending"] = dict(
            c.execute(
                """select state,count(*) from jobs
            where target=? and state in ('queued','review','skipped') group by state""",
                (t["id"],),
            )
        )
    return list(
        c.execute("""select j.id,j.event,j.due,t.name,json_extract(j.payload,'$.title') title
         from jobs j join targets t on j.target=t.id where j.state='queued' order by j.due,j.id limit 30""")
    )


def archive(c, page):
    return list(
        c.execute(
            """select i.*,t.name,t.chat is null site,
        (select count(*) from posts p where p.issue=i.id) articles,
        (select count(*) from jobs j where j.issue=i.id) jobs,
        (select count(*) from jobs j where j.issue=i.id and j.state='sent') delivered
        from issues i join targets t on t.id=i.target order by i.id desc limit 21 offset ?""",
            (page * 20,),
        )
    )


def analytics(c, q, start, page):
    kinds = [
        r[0]
        for r in c.execute(
            "select distinct kind from log where at>=? order by kind", (start,)
        )
    ]
    kind = q.get("kind", "")
    logs = list(
        c.execute(
            """select * from log where at>=? and (?='' or kind=?)
             order by id desc limit 101 offset ?""",
            (start, kind, kind, page * 100),
        )
    )
    topics = list(
        c.execute(
            """select topic,count(*) n from posts where at>=?
        group by topic order by n desc limit 6""",
            (start,),
        )
    )
    check_state = (
        "review"
        if c.execute("select 1 from jobs where state='review' limit 1").fetchone()
        else "skipped"
    )
    checks = list(
        c.execute(
            f"""select {REVIEW_REASON} reason,count(*) n
        from jobs j join targets t on t.id=j.target join events e on e.id=j.event
        left join ai_checks a on a.event=j.event and a.version=j.version and a.lang=j.lang
        where j.state=? group by 1 order by n desc limit 6""",
            (check_state,),
        )
    )
    return dict(
        logs=logs[:100],
        more_logs=len(logs) > 100,
        kinds=kinds,
        top_topics=topics,
        checks=checks,
        check_state=check_state,
        skipped=c.execute("select count(*) from jobs where state='skipped'").fetchone()[
            0
        ],
        published=c.execute(
            "select count(*) from posts where at>=?", (start,)
        ).fetchone()[0],
        requests=c.execute(
            "select count(*) total,count(*) filter(where status='OK') ok from usage where at>=?",
            (start,),
        ).fetchone(),
    )
