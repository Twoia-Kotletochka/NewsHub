import re

from text_unidecode import unidecode

from .db import digest, get, now

ALIASES = {
    "kyiv": "киев киева київ києві киеве kiev kyiv києва",
    "ukraine": "украина україна украине україни ukraine",
    "summit": "саммит саміт summit",
    "energy": "энергетика енергетика energy энергетике енергетики",
    "train": "поезд потяг train",
    "launch": "запуск запустили launches launched запускают",
    "bridge": "мост міст bridge",
    "paris": "париж париже парижі paris",
    "berlin": "берлин берліні берлине berlin",
    "eu": "ес єс eu",
    "nasa": "наса nasa",
    "space": "космос космосе космосі space",
    "open": "открыли відкрили opens opened",
    "government": "government govt уряд правительство кабмін кабмин",
    "approve": "схвалив затвердив затвердила схвалили одобрил утвердил утвердили approved approves",
    "charter": "статут статуту устав устава charter",
    "new": "new новый новую новий нову нового",
    "sanctions": "санкций санкции санкціями санкцій санкції sanctions",
    "package": "пакет пакета пакету package",
    "border": "граница границе границы кордон кордоні кордону border",
    "quake": "землетрясение землетрясения землетрус землетрусу earthquake quake",
    "china": "китай китае китаї китаю china",
    "japan": "япония японии японія японії japan",
    "museum": "музей музея музею museum",
    "city": "город місті городі городе місто city",
    "park": "парк парка парку park",
    "election": "выборы выборах выборов вибори виборів виборах election elections",
    "president": "президент президента president",
    "rates": "ставки ставка ставку rate rates",
    "centralbank": "центробанк нацбанк центробанка нацбанка нбу nbu",
    "increase": "повысил підвищив поднял raises raised",
    "decrease": "снизил знизив уменьшил cuts lowered",
    "london": "лондон лондоне лондоні london",
}
WORDS = {word: k for k, v in ALIASES.items() for word in v.split()}
FORECAST = re.compile(
    r"\b(може|можуть|может|могут|планир\w*|планує|очікується|ожидается|вероятно|may|could|expected)\b",
    re.I,
)
RISK = re.compile(
    r"прекращени[ея] огня|припинення вогню|cease[ -]?fire|перемир|"
    r"опроверг|спростув|спростов|запереч|отрица(?!тель)|denies|denied|unconfirmed|alleged|"
    r"загиб|погиб|убит|убийств|вбивств|killed|пострада|поранен|injured|"
    r"атак[аиуеіою]|(?<!гос)удар|взрыв|вибух|explosion|обстр[еі]л|shelling|"
    r"військов|военн|military|\b(?:ВСУ|ЗСУ)\b|мобилизаци|мобілізаці|"
    r"боев\w* столкновен|бойов\w* зіткнен|обмен\w* пленн|обмін\w* полонен",
    re.IGNORECASE,
)


def terms(text):
    words = re.findall(r"\w+", text.lower())
    return {
        WORDS.get(w, unidecode(w).lower()[:7])
        for w in words
        if (len(w) > 3 or w in WORDS or w.isdigit())
        and w
        not in (
            "this",
            "that",
            "from",
            "after",
            "with",
            "сегодня",
            "стало",
            "через",
            "після",
            "about",
            "будет",
            "новости",
            "новини",
            "после",
        )
    }


def compatible(left, right):
    # A common subject alone cannot reconcile conflicting places or actions.
    for group in (
        {"china", "japan", "ukraine"},
        {"london", "berlin", "kyiv", "paris"},
        {"increase", "decrease"},
        {"bridge", "park", "museum", "train"},
    ):
        a, b = left & group, right & group
        if a and b and a.isdisjoint(b):
            return False
    return True


def candidates(c, tokens, topic, at):
    if not tokens:
        return []
    keys = sorted(tokens)[:32]
    sql = f"""select e.id,e.terms,e.title from keywords k join events e on e.id=k.event
 where word in ({",".join("?" for _ in keys)}) and e.updated>=? and
 (topic=? or topic='Общие' or ?='Общие') group by e.id order by count(*) desc limit 20"""
    found = []
    for r in c.execute(sql, (*keys, at - 36 * 3600, topic, topic)):
        other = set(r["terms"].split())
        common = tokens & other
        n = len(common)
        if n >= 2 and compatible(tokens, other):
            found.append((n / len(tokens | other), n, r["id"], r["title"]))
    return sorted(found, reverse=True)


def stories(c, id):
    return list(
        c.execute(
            "select s.*,f.name,f.country,f.family,f.priority from stories s join feeds f on s.feed=f.id where event=? order by received desc,s.id desc",
            (id,),
        )
    )


def score(c, id, at):
    rows = stories(c, id)
    if not rows:
        return
    event = c.execute("select * from events where id=?", (id,)).fetchone()
    families = len({r["family"].casefold() for r in rows})
    age = at - max(min(r["published"] or r["received"], at) for r in rows)
    focus = get(c, "focus", "Украина").split(",")
    return importance(event, families, age, max(r["priority"] for r in rows), focus)


def importance(event, families, age, priority, focus):
    points = {
        "новизна": 15 if event["version"] == 1 else 10,
        "свежесть": max(0, 25 - age // 3600),
        "масштаб": min(15, 5 * families),
        "регион": 10 if event["region"] in focus else 0,
        "подтверждения": min(30, (families - 1) * 15),
        "приоритет": priority,
    }
    return min(100, max(0, sum(points.values()))), ", ".join(
        f"{k} {v:+d}" for k, v in points.items()
    )


def refresh(c, id):
    rows = stories(c, id)
    if not rows:
        c.execute("update events set score=0,review=1 where id=?", (id,))
        return
    s, why = score(c, id, now())
    review = any(RISK.search(r["title"] + " " + r["body"]) for r in rows)
    review = review or bool(
        c.execute("select review from events where id=?", (id,)).fetchone()[0]
    )
    c.execute(
        "update events set score=?,reason=?,review=? where id=?", (s, why, review, id)
    )


def new_event(c, title, topic, region, t):
    id = c.execute(
        "insert into events(title,topic,region,created,updated,terms) values(?,?,?,?,?,?)",
        (title, topic, region, now(), now(), " ".join(t)),
    ).lastrowid
    c.executemany("insert into keywords values(?,?)", [(w, id) for w in t])
    return id


def significant(before, after):
    old = before["title"] + " " + before["body"]
    new = after["title"] + " " + after["body"]
    # A changed number or a denial can reverse a fact without changing other words.
    return (
        re.findall(r"\d+", old) != re.findall(r"\d+", new)
        or bool(RISK.search(old)) != bool(RISK.search(new))
        or len(terms(old) ^ terms(new)) >= 3
    )


def revise(c, id):
    c.execute(
        "update events set version=version+1,updated=?,review=0 where id=?", (now(), id)
    )
    c.execute(
        """update jobs set state=case when target in (
            select id from targets where json_extract(rule,'$.mode')='review'
        ) then 'review' else 'obsolete' end
        where event=? and state='queued' and manual=1""",
        (id,),
    )
    c.execute(
        "update jobs set state='obsolete' where event=? and state in ('review','queued') and manual=0",
        (id,),
    )


def regroup(c, item, other):
    row = c.execute(
        "select s.*,e.topic,e.region from stories s join events e on s.event=e.id where s.id=?",
        (item,),
    ).fetchone()
    if not row or other == row["event"]:
        raise ValueError()
    if not other:
        other = new_event(
            c, row["title"], row["topic"], row["region"], terms(row["title"])
        )
    elif not c.execute("select 1 from events where id=?", (other,)).fetchone():
        raise ValueError()
    else:
        revise(c, other)
    revise(c, row["event"])
    c.execute("update stories set event=? where id=?", (other, item))
    for i in [other, row["event"]]:
        first = c.execute(
            "select title from stories where event=? limit 1", (i,)
        ).fetchone()
        c.execute("delete from keywords where event=?", (i,))
        if first:
            t = terms(first[0])
            c.execute(
                "update events set title=?,terms=? where id=?",
                (first[0], " ".join(t), i),
            )
            c.executemany("insert into keywords values(?,?)", [(w, i) for w in t])
        refresh(c, i)


def ingest(c, f, i):
    fingerprint = (
        digest(i["title"] + " " + i["body"]) if len(i["body"]) >= 100 else None
    )
    old = c.execute(
        "select * from stories where (feed=? and guid=?) or url=? or fingerprint=? limit 1",
        (f["id"], i["guid"], i["url"], fingerprint),
    ).fetchone()
    if old:
        if old["feed"] != f["id"] or (i["title"], i["body"]) == (
            old["title"],
            old["body"],
        ):
            return 0
        if i["modified"] and old["modified"] and i["modified"] <= old["modified"]:
            return 0
        id = old["event"]
        c.execute(
            "insert into revisions(story,at,title,body) values(?,?,?,?)",
            (old["id"], now(), old["title"], old["body"]),
        )
        if not c.execute(
            "update or ignore stories set title=?,body=?,modified=?,fingerprint=? where id=?",
            (i["title"], i["body"], i["modified"], fingerprint, old["id"]),
        ).rowcount:
            return 0
        if not significant(old, i):
            return 0
        revise(c, id)
        t = terms(i["title"])
        c.execute("delete from keywords where event=?", (id,))
        c.executemany("insert into keywords values(?,?)", [(w, id) for w in t])
        c.execute(
            "update events set title=?,terms=? where id=?",
            (i["title"], " ".join(t), id),
        )
    else:
        t = terms(i["title"])
        matches = candidates(c, t, f["topic"], now())
        if (
            matches
            and matches[0][1] >= 3
            and matches[0][0] >= 0.5
            and (len(matches) == 1 or matches[0][0] > matches[1][0])
            and bool(FORECAST.search(i["title"]))
            == bool(FORECAST.search(matches[0][3]))
            and not c.execute(
                "select 1 from stories where event=? and abs(published-?)>129600 limit 1",
                (matches[0][2], i["published"]),
            ).fetchone()
        ):
            id = matches[0][2]
            if not c.execute(
                "select 1 from stories s join feeds f on f.id=s.feed where event=? and family=?",
                (id, f["family"]),
            ).fetchone():
                revise(c, id)
        else:
            id = new_event(c, i["title"], f["topic"], f["region"], t)
        c.execute(
            "insert into stories(feed,event,guid,url,title,body,lang,published,modified,received,fingerprint) values(?,?,?,?,?,?,?,?,?,?,?)",
            (
                f["id"],
                id,
                i["guid"],
                i["url"],
                i["title"],
                i["body"],
                f["lang"],
                i["published"],
                i["modified"],
                now(),
                fingerprint,
            ),
        )
    refresh(c, id)
    return 1
