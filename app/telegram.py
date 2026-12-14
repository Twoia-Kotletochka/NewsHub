import asyncio
import html
import json
import os
import re
from zoneinfo import ZoneInfo

import aiohttp

from .db import db, get, log, now, put, reveal
from .publishing import approve, quiet


def allowed():
    return os.getenv("NEWSHUB_TELEGRAM") == "live"


def length(text):
    return len(text.encode("utf-16-le")) // 2


def escaped(value, budget):
    text = html.escape(value)
    if length(text) <= budget:
        return text
    return html.escape(value[: budget // 6]) + "…"


def parts(jobs, date, base, signature=""):
    esc = html.escape
    first = jobs[0][1]
    text = (
        f"<b>{escaped(first['issue_title'], 900)}</b>\n{escaped(first['intro'], 3000)}\n\n"
        if first.get("issue_title")
        else ""
    )
    for j, p in jobs:
        prefix = (
            ("Оновлено" if j["lang"] == "uk" else "Обновлено") + " · "
            if p["updated"]
            else ""
        )
        block = f"<b>{prefix}{escaped(p['title'], 700)}</b>\n{escaped(p['body'], 3000)}\n{date:%H:%M} · {escaped(p['region'], 180)}"
        links = p["links"] + (
            [dict(url=f"{base}/news/{j['event']}", name="Сайт")] if base else []
        )
        for s in links:
            line = f'\n<a href="{esc(s["url"])}">{esc(s["name"])}</a>'
            if length(line) > 3990:
                continue
            if length(block + line) <= 4000:
                block += line
            else:
                if text:
                    yield text
                    text = ""
                yield block
                block = line.lstrip()
        if text and length(text + block) > 3990:
            yield text.strip()
            text = ""
        text += block + "\n\n"
    if signature:
        footer = esc(signature[:120])
        if length(text + footer) > 4096:
            yield text.strip()
            text = ""
        text += footer
    if text:
        yield text.strip()


class Failure(Exception):
    def __init__(self, code, wait=0):
        self.code = code
        self.wait = wait


async def call(method, **kwargs):
    with db() as c:
        token = reveal(get(c, "bot"))
    if not token or not re.fullmatch(r"\d+:[\w-]+", token):
        raise Failure(401)
    if not allowed() and method not in (
        "getMe",
        "getChat",
        "getChatMember",
        "getWebhookInfo",
    ):
        raise Failure(403)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=40)) as client:
        async with client.post(
            "https://api.telegram.org/bot" + token + "/" + method,
            json=kwargs,
            allow_redirects=False,
        ) as r:
            data = await r.json()
            if not data.get("ok"):
                raise Failure(
                    r.status, data.get("parameters", {}).get("retry_after", 0)
                )
            return data["result"]


async def verify(id):
    with db() as c:
        chat = c.execute("select chat from targets where id=?", (id,)).fetchone()[0]
        token = get(c, "bot")
    if (await call("getWebhookInfo"))["url"]:
        raise ValueError()
    me = await call("getMe")
    dest = await call("getChat", chat_id=chat)
    if str(dest["id"]) != chat:
        raise ValueError()
    if dest["type"] != "private":
        member = await call("getChatMember", chat_id=chat, user_id=me["id"])
        if member["status"] not in ("administrator", "creator", "member"):
            raise ValueError()
        if dest["type"] == "channel" and not member.get("can_post_messages"):
            raise ValueError()
        if member["status"] == "member" and not dest.get("permissions", {}).get(
            "can_send_messages"
        ):
            raise ValueError()
    with db() as c:
        if token == get(c, "bot"):
            c.execute("update targets set verified=? where id=?", (now(), id))


def finish(c, issue):
    if not c.execute(
        "select 1 from parts where issue=? and state!='sent'", (issue,)
    ).fetchone():
        c.execute("update jobs set state='sent' where issue=?", (issue,))


async def deliver():
    if not allowed():
        return
    with db() as c:
        if get(c, "paused") or not get(c, "polling") or get(c, "tg_until", 0) > now():
            return
        rows = c.execute(
            """select p.*,t.rule,t.chat,t.active,i.at from parts p join issues i on i.id=p.issue
  join targets t on t.id=i.target where t.verified>0 and t.active>0 and p.state='pending' and p.due<=?
  and not exists(select 1 from parts b where b.issue=p.issue and b.id<p.id and b.state!='sent') order by p.id""",
            (now(),),
        )
        for p in rows:
            r = json.loads(p["rule"])
            if r["mode"] == "pause":
                continue
            if quiet(r, now(), ZoneInfo(get(c, "zone", "Europe/Kyiv"))):
                low = c.execute(
                    "select min(json_extract(payload,'$.score')) from jobs where issue=?",
                    (p["issue"],),
                ).fetchone()[0]
                if not r["interrupt"] or low is None or low < r["urgent"]:
                    continue
            if p["at"] < p["active"] or now() - p["at"] > 86400:
                c.execute("update parts set state='expired' where id=?", (p["id"],))
                continue
            c.execute(
                "update parts set state='sending',attempts=attempts+1 where id=?",
                (p["id"],),
            )
            break
        else:
            return
    msg = err = None
    delay = 0
    try:
        result = await call(
            "sendMessage",
            chat_id=p["chat"],
            text=p["body"],
            parse_mode="HTML",
            link_preview_options={"is_disabled": True},
        )
        msg = result["message_id"]
        state = "sent"
    except Failure as e:
        err = str(e.code)
        delay = max(5, e.wait)
        state = "pending" if e.code == 429 and p["attempts"] < 5 else "failed"
    except Exception:
        err = "Результат неизвестен"
        state = "unknown"
    with db() as c:
        c.execute(
            "update parts set state=?,message_id=?,error=?,due=? where id=?",
            (state, msg, err, now() + delay, p["id"]),
        )
        if err == "429":
            put(c, "tg_until", now() + delay)
        finish(c, p["issue"])
        log(c, "Telegram", f"#{p['issue']} · {err or state}")


COMMANDS = [
    "/start",
    "/help",
    "/status",
    "/digest",
    "/sources",
    "/settings",
    "/pause",
    "/resume",
]


def command(c, message):
    who = str(message.get("from", {}).get("id"))
    if message.get("chat", {}).get("type") != "private" or who not in [
        i.strip() for i in get(c, "admins", "").split(",") if i.strip()
    ]:
        return
    args = message.get("text", "").split()
    cmd = args[0] if args else ""
    if cmd in ("/pause", "/resume"):
        put(c, "paused", cmd == "/pause")
        log(c, "Telegram", cmd)
    if cmd in ("/status", "/pause", "/resume"):
        return "Пауза" if get(c, "paused") else "Работает"
    if cmd == "/sources":
        return "Активных лент · " + str(
            c.execute("select count(*) from feeds where state='on'").fetchone()[0]
        )
    if cmd == "/settings":
        return "\n".join(
            r["name"] + " · " + json.loads(r["rule"])["mode"]
            for r in c.execute("select * from targets")
        )
    if cmd == "/digest":
        lines = []
        for row in c.execute(
            "select j.id,t.name,j.payload from jobs j join targets t on t.id=j.target where state='review' limit 3"
        ):
            p = json.loads(row["payload"])
            lines.append(
                f"{row['name']} · {p['title']}\n{p['body']}\n/approve {row['id']} · /reject {row['id']}"
            )
        if not lines:
            lines = [
                r[0]
                for r in c.execute(
                    "select json_extract(payload,'$.title') from posts order by id desc limit 5"
                )
            ]
        return "\n\n".join(lines) or "Нет выпусков"
    if cmd in ("/approve", "/reject") and len(args) == 2:
        try:
            approve(c, int(args[1]), cmd == "/approve")
        except ValueError:
            return "Нет в очереди"
        return "Готово"
    return "NewsHub · " + " ".join(COMMANDS)


async def polling():
    with db() as c:
        if not allowed() or not get(c, "bot") or not get(c, "admins"):
            if get(c, "polling"):
                put(c, "polling", False)
            return
        offset = get(c, "offset", 0)
        checking = not get(c, "polling")
    try:
        if checking and (await call("getWebhookInfo"))["url"]:
            raise Failure(409)
        updates = await call(
            "getUpdates", offset=offset, timeout=20, allowed_updates=["message"]
        )
        with db() as c:
            put(c, "polling", True)
        for update in updates:
            message = update.get("message", {})
            with db() as c:
                put(c, "offset", update["update_id"] + 1)
                answer = (
                    command(c, message)
                    if now() - message.get("date", 0) < 300
                    else None
                )
            if answer:
                await call(
                    "sendMessage",
                    chat_id=message["chat"]["id"],
                    text=answer[:3800],
                    reply_markup=dict(
                        keyboard=[
                            [dict(text=x) for x in COMMANDS[i : i + 2]]
                            for i in range(0, 8, 2)
                        ],
                        resize_keyboard=True,
                    ),
                )
    except Exception as e:
        with db() as c:
            put(c, "polling", False)
            log(c, "Telegram", str(getattr(e, "code", type(e).__name__)))
        await asyncio.sleep(max(60, getattr(e, "wait", 0)))
