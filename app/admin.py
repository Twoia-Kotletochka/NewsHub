import json
import sqlite3
from datetime import datetime
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo, available_timezones

import regex
from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from . import ai, events, feeds, moderation
from . import db as storage
from . import publishing as pub
from .db import backup, db, get, log, now, put, rule, seal

router = APIRouter(prefix="/admin")
NAV = {
    "Редакция": [
        ("home", "layout-dashboard", "Обзор"),
        ("feed", "newspaper", "Лента новостей"),
        ("saved", "bookmark", "Сохранённые"),
        ("issues", "files", "Дайджесты"),
    ],
    "Управление": [
        ("sources", "rss", "Источники"),
        ("automation", "zap", "Автоматизация"),
        ("schedule", "calendar-days", "Расписание"),
        ("channels", "send", "Публикации"),
        ("stats", "chart-column", "Аналитика"),
    ],
    "Система": [
        ("ai", "bot", "ИИ"),
        ("tg", "send", "Telegram"),
        ("settings", "settings", "Настройки"),
    ],
}
TITLES = {k: t for group in NAV.values() for k, _, t in group} | dict(
    edit="Редактор", setup="Начальная настройка", event="Материалы события"
)
MODES = dict(auto="Автоматически", manual="Вручную", review="Одобрение", pause="Пауза")


def redirect(tab="home", **params):
    return RedirectResponse("/admin?" + urlencode(dict(tab=tab, **params)), 303)


def localtime(value, zone):
    if not value:
        return now()
    wall = datetime.fromisoformat(value).replace(tzinfo=zone, fold=0)
    at = int(wall.timestamp())
    if datetime.fromtimestamp(at, zone) != wall:
        raise ValueError("Время пропущено при переводе часов")
    return at


def listing(c, tab, q, offset, zone):
    cond = ["exists(select 1 from stories where event=e.id)"]
    args = []
    if tab == "saved":
        cond.append("saved=1")
    for k, col in [
        ("region", "e.region"),
        ("topic", "e.topic"),
        ("lang", "s.lang"),
        ("country", "f.country"),
        ("source", "f.id"),
    ]:
        if q.get(k):
            cond.append(col + "=?")
            args.append(q[k])
    for k, col in [("priority", "f.priority"), ("minimum", "score")]:
        if q.get(k):
            cond.append(col + ">=?")
            args.append(int(q[k]))
    if q.get("since"):
        cond.append("e.updated>=?")
        args.append(localtime(q["since"], zone))
    if q.get("until"):
        cond.append("e.updated<=?")
        args.append(localtime(q["until"], zone))
    for k, op in [("q", ""), ("exclude", "not")]:
        if q.get(k):
            cond.append(
                f"{op} instr(fold(e.title||' '||s.title||' '||f.name||' '||s.body),?)"
            )
            args.append(q[k].casefold())
    if q.get("regex"):
        pat = regex.compile(q["regex"][:80], regex.I)
        c.create_function(
            "match_title", 1, lambda text: bool(pat.search(text, timeout=0.001))
        )
        cond.append("match_title(e.title)")
    c.create_function("fold", 1, str.casefold)
    sql = """select e.*,count(distinct f.family) n,group_concat(distinct f.name) names
 from events e join stories s on s.event=e.id join feeds f on s.feed=f.id where """ + " and ".join(
        cond
    )
    return list(
        c.execute(
            sql + " group by e.id order by e.updated desc,e.id desc limit 31 offset ?",
            (*args, offset),
        )
    )


def dashboard(c, start, at):
    metrics = []
    for table, col, label, ic in [
        ("stories", "received", "Собрано новостей", "newspaper"),
        ("events", "created", "Событий", "layers"),
        ("feeds", "success", "Источники", "rss"),
        ("issues", "at", "Дайджесты", "send"),
    ]:
        series = [0] * 12
        for i, v in c.execute(
            f"select min(11,({col}-?)*12/?) b,count(*) from {table} where {col}>=? group by b",
            (start, max(1, at - start), start),
        ):
            series[i] = v
        high = max(series) or 1
        metrics.append(
            (
                label,
                ic,
                sum(series),
                " ".join(
                    f"{i * 9},{34 - n * 32 / high:.1f}" for i, n in enumerate(series)
                ),
            )
        )
    areas = list(
        c.execute(
            "select region,count(*) n from events where created>=? group by region order by n desc limit 5",
            (start,),
        )
    )
    return dict(
        metrics=metrics,
        areas=areas,
        total=metrics[1][2] or 1,
        coordinates={
            "Украина": (418, 70),
            "Европа": (365, 78),
            "Балтия": (395, 57),
            "Европа и мир": (365, 78),
            "Северная Америка": (160, 94),
            "Азия": (578, 110),
            "Африка": (410, 192),
            "Латинская Америка": (273, 196),
            "Океания": (631, 220),
            "Грузия": (449, 95),
            "Ближний Восток": (463, 118),
        },
    )


def context(c, q, tab, id, page):
    from .telegram import allowed

    at = now()
    zone = ZoneInfo(get(c, "zone", "Europe/Kyiv"))
    targets = [
        dict(dict(t), rule=json.loads(t["rule"]))
        for t in c.execute("select * from targets")
    ]
    today = datetime.fromtimestamp(at, zone).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    start = int(today.timestamp()) - (int(q.get("days", 1)) - 1) * 86400
    data = dict(
        nav=NAV,
        pending_reviews=c.execute(
            "select count(*) from jobs where state='review'"
        ).fetchone()[0],
        labels=TITLES,
        tab=tab,
        q=q,
        id=id,
        page=page,
        zone=str(zone),
        zones=sorted(available_timezones()),
        modes=MODES,
        targets=targets,
        paused=get(c, "paused"),
        ready=get(c, "ready"),
        last=get(c, "last"),
        originals=get(c, "originals"),
        language=get(c, "language", "ru"),
        focus=get(c, "focus", "Украина"),
        brand_name=get(c, "brand", "NewsHub"),
        badge=get(c, "badge", ""),
        caption=get(c, "caption", ""),
        public=get(c, "public", ""),
        admins=get(c, "admins", ""),
        bot=bool(get(c, "bot")),
        allowed=allowed(),
        cfg=get(c, "ai", ai.DEFAULT),
        key=bool(ai.key(c)),
        ai_status=get(c, "ai_status", "Нет запросов"),
        ai_retry_at=get(c, "cooldown", 0),
        size=round(storage.FILE.stat().st_size / 1048576, 2),
    )
    data["sources"] = list(c.execute("select * from feeds order by id"))
    data["topics"] = [
        r[0] for r in c.execute("select distinct topic from events order by topic")
    ]
    data["regions"] = [
        r[0] for r in c.execute("select distinct region from events order by region")
    ]
    if tab in ("home", "stats"):
        data.update(dashboard(c, start, at))
    if tab in ("home", "feed", "saved", "edit"):
        data["items"] = listing(c, tab, q, page * 30, zone)
    if tab == "ai":
        data["usage"] = ai.usage(c)
        data["models"] = ai.by_model(c)
        data["versions"] = get(c, "prompt_versions", {})
        data["prompts"] = {
            "classification": "Классификация",
            "ranking": "Оценка",
            "translation": "Перевод",
            "duplicates": "Дубликаты",
            "summary": "Сводка",
        }
    if tab == "sources":
        data["errors"] = (
            list(
                c.execute(
                    "select at,message from log where kind='RSS' and message like ? order by id desc limit 10",
                    (f"#{id} %",),
                )
            )
            if id
            else []
        )
        data["preview"] = get(c, "preview", [])
        data["source"] = next((s for s in data["sources"] if s["id"] == id), {})
    if tab == "event":
        data["revisions"] = list(
            c.execute(
                "select r.* from revisions r join stories s on s.id=r.story where s.event=? order by r.at desc limit 25",
                (id,),
            )
        )
        data.update(
            event=c.execute("select * from events where id=?", (id,)).fetchone(),
            stories=events.stories(c, id),
            variants=list(
                c.execute(
                    "select v.*,a.reason,a.related from variants v left join ai_checks a using(event,version,lang) where v.event=? order by v.version desc",
                    (id,),
                )
            ),
        )
    if tab == "edit":
        d = c.execute("select * from drafts where id=?", (id,)).fetchone()
        ids = (
            json.loads(d["items"]) if d else ([int(q["event"])] if "event" in q else [])
        )
        lang = q.get("lang") or (d["lang"] if d else data["language"])
        snapshots = {}
        for i in ids:
            e = c.execute("select * from events where id=?", (i,)).fetchone()
            if e:
                snapshots[i] = pub.snapshot(c, e, lang)
        first = next(iter(snapshots.values()), {}) or {}
        data.update(
            draft=d or dict(title=first.get("title", ""), body=first.get("body", "")),
            planned=get(c, f"draft_time:{id}", "") if d else "",
            ids=ids,
            dest=json.loads(d["targets"]) if d else [int(q.get("target", 1))],
            lang=lang,
            snapshots=snapshots,
        )
    if tab in ("issues", "channels", "schedule"):
        data.update(moderation.queue(c, q, tab, page))
    if tab == "issues":
        data["drafts"] = list(
            c.execute("select * from drafts order by updated desc limit 100")
        )
    if tab == "channels":
        data["parts"] = list(
            c.execute(
                "select p.*,t.name from parts p join issues i on i.id=p.issue join targets t on t.id=i.target order by p.id desc limit 50"
            )
        )
    if tab == "stats":
        data["logs"] = list(
            c.execute(
                "select * from log order by id desc limit 100 offset ?", (page * 100,)
            )
        )
    for t in targets:
        t["next"] = (
            pub.next_slot(t["rule"], at, zone)
            if t["rule"]["mode"] in ("auto", "review")
            else None
        )
    return data


@router.get("")
def admin(request: Request, tab: str = "home", id: int = 0, page: int = 0):
    from .main import render

    try:
        with db() as c:
            data = context(
                c,
                request.query_params,
                tab if tab in TITLES else "home",
                id,
                max(0, page),
            )
        return render(request, "admin", **data)
    except (ValueError, regex.error, sqlite3.OperationalError):
        return redirect("feed", error="Проверьте фильтры")


@router.get("/export/{fmt}")
def export(fmt: str):
    with db() as c:
        return Response(
            feeds.export(c, fmt),
            headers={
                "Content-Disposition": "attachment; filename=feeds."
                + ("opml" if fmt == "opml" else "csv")
            },
        )


def editorial(c, f, id, zone, save_only=False):
    ids = list(dict.fromkeys(map(int, f.getlist("items"))))
    targets = list(map(int, f.getlist("targets")))
    title, body, lang = f["title"].strip()[:200], f["body"].strip()[:700], f["lang"]
    if lang not in ("ru", "uk"):
        raise ValueError()
    values = (title, body, lang, json.dumps(ids), json.dumps(targets), now())
    if id:
        c.execute(
            "update drafts set title=?,body=?,lang=?,items=?,targets=?,updated=? where id=?",
            (*values, id),
        )
    else:
        id = c.execute(
            "insert into drafts(title,body,lang,items,targets,updated) values(?,?,?,?,?,?)",
            values,
        ).lastrowid
    put(c, f"draft_time:{id}", f.get("due", "")[:20])
    if save_only:
        return id
    if f["action"] == "draft":
        return redirect("edit", id=id, ok="Сохранено")
    if (
        not get(c, "ready")
        or not ids
        or not targets
        or not title
        or (len(ids) == 1 and not body)
    ):
        raise ValueError()
    due = localtime(f.get("due"), zone)
    count = 0
    for target in targets:
        t = c.execute("select * from targets where id=?", (target,)).fetchone()
        if not t["active"] or (t["chat"] and not get(c, "polling")):
            raise ValueError()
        r = json.loads(t["rule"])
        for i in ids:
            e = c.execute("select * from events where id=?", (i,)).fetchone()
            p = pub.snapshot(c, e, lang)
            p.update(draft=id)
            if len(ids) == 1:
                p.update(title=title, body=body, lang=lang)
                old = c.execute(
                    "select * from jobs where target=? and event=? and version=? and lang=?",
                    (target, i, e["version"], lang),
                ).fetchone()
                if old and old["state"] == "sent" and target == 1:
                    previous = json.loads(old["payload"])
                    if (title, body) != (previous["title"], previous["body"]):
                        events.revise(c, i)
                        e = c.execute(
                            "select * from events where id=?", (i,)
                        ).fetchone()
                        p.update(version=e["version"], updated=True)
                elif old and old["state"] in ("queued", "review", "rejected"):
                    c.execute("delete from jobs where id=?", (old["id"],))
            else:
                p.update(issue_title=title, intro=body)
                if not p["body"]:
                    raise ValueError()
            state = "review" if e["review"] or r["mode"] == "review" else "queued"
            count += pub.enqueue(c, target, e, dict(r, lang=lang), state, due, p, True)
    return redirect("channels", ok=f"Добавлено в очередь · {count}")


def change(c, action, f, id, tab, request):
    from .main import render

    zone = ZoneInfo(get(c, "zone", "Europe/Kyiv"))
    if action == "save_source":
        feeds.save(c, feeds.source(f), id)
    elif action == "bulk":
        ids = list(map(int, f.getlist("ids")))
        state = f["state"]
        if state not in ("on", "off", "archive", "check"):
            raise ValueError()
        for i in ids:
            if state == "check":
                c.execute("update feeds set due=0 where id=? and state='on'", (i,))
            else:
                c.execute("update feeds set state=? where id=?", (state, i))
    elif action == "import":
        rows = get(c, "preview", [])
        for i in f.getlist("ids"):
            if "error" not in rows[int(i)]:
                feeds.save(c, rows[int(i)])
        put(c, "preview", [])
    elif action == "settings":
        if f["language"] not in ("ru", "uk"):
            raise ValueError()
        put(c, "zone", str(ZoneInfo(f["zone"])))
        put(c, "language", f["language"])
        put(c, "focus", f["focus"][:200])
        put(c, "brand", f["brand"].strip()[:40] or "NewsHub")
        put(c, "badge", f.get("badge", "").strip()[:4])
        put(c, "caption", f.get("caption", "").strip()[:100])
        base = f["public"].rstrip("/")
        if base and (
            not feeds.url(base).startswith("https://") or urlsplit(base).query
        ):
            raise ValueError()
        put(c, "public", base)
        put(c, "originals", bool(f.get("originals")))
    elif action == "metadata":
        c.execute(
            "update events set topic=?,region=?,happened=? where id=?",
            (
                f["topic"][:60],
                f["region"][:60],
                localtime(f["happened"], zone) if f.get("happened") else None,
                id,
            ),
        )
        events.refresh(c, id)
        return redirect("event", id=id)
    elif action == "ready":
        put(c, "ready", True)
        return redirect()
    elif action == "pause":
        put(c, "paused", not get(c, "paused"))
    elif action == "backup":
        backup(c)
        log(c, "Копия", "Проверена")
    elif action == "saved":
        c.execute("update events set saved=1-saved where id=?", (id,))
    elif action == "regroup":
        events.regroup(c, int(f["story"]), int(f.get("other") or 0))
        return redirect("event", id=id)
    elif action in ("draft", "publish"):
        return editorial(c, f, id, zone)
    elif action in ("approve", "reject"):
        params = moderation.filters(request.query_params)
        params["page"] = request.query_params.get("page", "0")
        try:
            pub.approve(c, id, action == "approve")
        except ValueError:
            return redirect(
                tab, error="Задание изменилось. Проверьте текущую версию.", **params
            )
        log(c, "Панель", action + " #" + str(id))
        return redirect(
            tab, ok="Одобрено" if action == "approve" else "Отклонено", **params
        )
    elif action in ("rule", "simulate"):
        t = c.execute("select * from targets where id=?", (id,)).fetchone()
        old = json.loads(t["rule"])
        if t["chat"]:
            old.setdefault("signature", "")
        r = pub.read_rule(f, old)
        if action == "simulate":
            at = localtime(f.get("time"), zone)
            ctx = context(c, request.query_params, "automation", id, 0)
            for target in ctx["targets"]:
                if target["id"] == id:
                    target["rule"] = r
            return render(
                request,
                "admin",
                **ctx,
                simulation=pub.select(c, t, r, at, True),
                changes={k: (v, r[k]) for k, v in old.items() if r[k] != v},
                simtime=f.get("time"),
            )
        c.execute("update targets set rule=? where id=?", (json.dumps(r), id))
        c.execute(
            "delete from jobs where target=? and state in ('queued','review') and manual=0",
            (id,),
        )
    elif action == "ai":
        base = f["base"].strip().rstrip("/")
        if base:
            ai.check_base(base)
        if base != get(c, "ai", ai.DEFAULT)["base"]:
            put(c, "ai_key", None)
        if f.get("key"):
            put(c, "ai_key", seal(f["key"].strip()))
        cfg = dict(
            base=base,
            model=f["model"].strip(),
            enabled=bool(f.get("enabled")),
            json_mode=bool(f.get("json_mode")),
            prompts={k: f[k][:500] for k in ai.PROMPTS},
        )
        cfg["minimum"] = int(f["minimum"])
        if not 0 <= cfg["minimum"] <= 100:
            raise ValueError()
        if cfg["enabled"] and (not base or not cfg["model"]):
            raise ValueError()
        old = get(c, "ai", ai.DEFAULT)
        versions = get(c, "prompt_versions", {})
        for task, value in cfg["prompts"].items():
            if not value.strip():
                raise ValueError()
            if old["prompts"][task] != value:
                history = versions.setdefault(task, [])
                n = history[-1]["version"] + 1 if history else 1
                history.append(dict(version=n, at=now(), text=old["prompts"][task]))
                versions[task] = history[-10:]
        put(c, "prompt_versions", versions)
        put(c, "ai", cfg)
        if f.get("key") or old["base"] != base:
            put(c, "cooldown", 0)
            put(c, "ai_fail", 0)
            put(c, "ai_status", "Настройки подключения изменены")
    elif action == "tg":
        admins = f["admins"].strip()
        if admins and not all(i.strip().isdigit() for i in admins.split(",")):
            raise ValueError()
        put(c, "admins", admins)
        if f.get("token"):
            put(c, "bot", seal(f["token"].strip()))
            put(c, "offset", 0)
            put(c, "polling", False)
            c.execute("update targets set active=0,verified=0 where chat is not null")
    elif action == "target":
        chat = str(int(f["chat"]))
        c.execute(
            "insert into targets(name,chat,rule) values(?,?,?)",
            (f["name"][:80], chat, json.dumps(rule())),
        )
    elif action in ("disable", "enable"):
        from .telegram import allowed

        if action == "enable" and (not allowed() or not get(c, "polling")):
            raise ValueError()
        if action == "disable":
            c.execute(
                "update jobs set state='obsolete' where target=? and state in ('queued','review')",
                (id,),
            )
        c.execute(
            "update targets set active=? where id=? and verified>0 and chat is not null",
            (now() if action == "enable" else 0, id),
        )
    elif action in ("retry", "confirm"):
        from .telegram import finish

        c.execute(
            "update parts set state=?,due=?,error=null where id=? and state in ('failed','unknown')",
            ("pending" if action == "retry" else "sent", now(), id),
        )
        finish(c, c.execute("select issue from parts where id=?", (id,)).fetchone()[0])
    else:
        raise ValueError()
    log(c, "Панель", action + " #" + str(id))
    return redirect(tab, ok="Сохранено")


@router.post("")
async def post(request: Request):
    f = await request.form()
    action = f.get("action")
    tab = f.get("tab", "home")
    try:
        id = int(f.get("id") or 0)
        if action == "preview":
            data = await f["file"].read()
            with db() as c:
                put(c, "preview", feeds.catalog(c, data))
            return redirect("sources")
        if action == "probe":
            with db() as c:
                cfg = get(c, "ai", ai.DEFAULT)
                key = ai.key(c)
            models = await ai.request(cfg, key, "models")
            ok = any(m["id"] == cfg["model"] for m in models["data"])
            return redirect(
                "ai", ok="Модель найдена" if ok else "Нет модели в каталоге"
            )
        if action == "summary":
            if f["lang"] not in ("ru", "uk"):
                raise ValueError()
            await ai.summarize(id, f["lang"])
            with db() as c:
                ready = c.execute(
                    "select 1 from variants v join events e on v.event=e.id and v.version=e.version where e.id=? and v.lang=?",
                    (id, f["lang"]),
                ).fetchone()
                status = get(c, "ai_status", "Нет описания")
            if ready:
                return redirect("event", id=id, ok="Сводка готова")
            return redirect("event", id=id, error=f"Нет сводки · {status}")
        if action == "verify":
            from .telegram import verify

            await verify(id)
            return redirect("tg", ok="Права подтверждены")
        with db() as c:
            return change(c, action, f, id, tab, request)
    except Exception as e:
        with db() as c:
            log(c, "Ошибка", type(e).__name__)
        if action == "publish":
            try:
                with db() as c:
                    saved = editorial(
                        c,
                        f,
                        int(f.get("id") or 0),
                        ZoneInfo(get(c, "zone", "Europe/Kyiv")),
                        save_only=True,
                    )
                return redirect(
                    "edit",
                    error="Черновик сохранён. Проверьте активацию, получателей и готовность сводок.",
                    id=saved,
                )
            except (ValueError, KeyError):
                pass
        return redirect(
            tab,
            error="Не удалось выполнить действие. Проверьте данные и подключение.",
            id=f.get("id") or 0,
        )
