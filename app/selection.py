"""Select current events before spending gateway requests."""

import json
from collections import defaultdict
from zoneinfo import ZoneInfo

from .db import db, get, now
from .events import importance
from .publishing import decision


def shortlist(minimum):
    at = now()
    with db() as c:
        c.create_function("fold_family", 1, str.casefold)
        focus = get(c, "focus", "Украина").split(",")
        zone = ZoneInfo(get(c, "zone", "Europe/Kyiv"))
        rules = defaultdict(list)
        for target in c.execute("select * from targets where active>0"):
            r = json.loads(target["rule"])
            if r["mode"] in ("auto", "review"):
                rules[r["lang"]].append((target, r))

        batches = {}
        for lang, targets in rules.items():
            ranked = []
            seen = set(
                map(
                    tuple,
                    c.execute(
                        "select target,event,version from jobs where lang=? and state!='obsolete' and event in (select id from events where updated>=?)",
                        (lang, at - 86400),
                    ),
                )
            )
            rows = c.execute(
                """
                select e.*, max(coalesce(s.published,s.received)) latest,
                       max(f.priority) priority,count(distinct fold_family(f.family)) families
                from events e join stories s on s.event=e.id join feeds f on f.id=s.feed
                where e.updated between ? and ?
                and not exists(select 1 from variants v where v.event=e.id and v.version=e.version and v.lang=?)
                and not exists(select 1 from ai_retry r where r.event=e.id and r.version=e.version and r.lang=? and r.due>?)
                group by e.id having latest>=? and max(length(trim(s.body)))>0
            """,
                (at - 86400, at, lang, lang, at, at - 86400),
            )
            for row in rows:
                e = dict(row)
                e["score"], _ = importance(
                    e, e["families"], max(0, at - e["latest"]), e["priority"], focus
                )
                if e["score"] < minimum:
                    continue
                for target, rule in targets:
                    if (
                        target["chat"]
                        and min(e["created"], e["latest"]) < target["active"]
                    ):
                        continue
                    if decision(rule, e, at, zone)[0] not in ("queued", "review"):
                        continue
                    if (target["id"], e["id"], e["version"]) in seen:
                        continue
                    ranked.append(e)
                    break
            if ranked:
                first = max(ranked, key=lambda e: (e["score"], e["latest"], -e["id"]))
                batches[lang] = [first["id"]]
                if len(ranked) > 1:
                    # Among the remaining leaders prefer another topic, then another region.
                    second = max(
                        (e for e in ranked if e["id"] != first["id"]),
                        key=lambda e: (
                            e["score"],
                            e["topic"] != first["topic"],
                            e["region"] != first["region"],
                            e["latest"],
                            -e["id"],
                        ),
                    )
                    batches[lang].append(second["id"])
        return batches
