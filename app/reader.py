import json
from datetime import datetime, timezone
from email.utils import format_datetime
from xml.etree import ElementTree as ET

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from .db import db, get

router = APIRouter()


def post(row):
    return dict(
        json.loads(row["payload"]),
        id=row["event"],
        published=row["at"],
        digest=row["issue"],
    )


def find(c, params, archive=False):
    try:
        limit = max(1, min(50, int(params.get("limit", 18))))
        cursor = int(params.get("cursor") or 2**62)
        start = int(params.get("from") or 0)
        end = int(params.get("to") or 2**62)
        minimum = int(params.get("importance") or 0)
    except ValueError:
        raise HTTPException(400)
    c.create_function("fold", 1, str.casefold)
    cond = ["at between ? and ?", "score>=?"]
    args = [start, end, minimum]
    if not archive and params.get("cursor"):
        # The public cursor stays a post ID. Resolve its position in the issue.
        cond.append("""(p.issue,p.score,p.id) < (
            select issue,score,id from posts where id=?
        )""")
        args.append(cursor)
    for k in ["lang", "region", "topic", "issue"]:
        if params.get(k):
            cond.append("p." + k + "=?")
            args.append(params[k])
    if params.get("q"):
        cond.append(
            "instr(fold(json_extract(payload,'$.title')||' '||json_extract(payload,'$.body')),?)"
        )
        args.append(params["q"].casefold())
    if not archive and not params.get("issue"):
        cond.append(
            "not exists(select 1 from posts n where n.event=p.event and n.lang=p.lang and n.id>p.id)"
        )
    sql = "select p.* from posts p where " + " and ".join(cond)
    if archive:
        sql = (
            "select max(id) id,issue,at,count(*) n,(select title from issues i where i.id=p.issue) title from ("
            + sql
            + ") p group by issue having max(id)<?"
        )
        args.append(cursor)
    order = "id desc" if archive else "p.issue desc,p.score desc,p.id desc"
    rows = list(c.execute(sql + f" order by {order} limit ?", (*args, limit + 1)))
    return dict(
        items=[dict(r) if archive else post(r) for r in rows[:limit]],
        cursor=rows[limit - 1]["id"] if len(rows) > limit else None,
    )


def detail(c, id, lang, issue=None):
    rows = list(
        c.execute(
            """select * from posts where event=? and (?='' or lang=?)
            and (? is null or issue<=?) order by id desc""",
            (id, lang, lang, issue, issue),
        )
    )
    if not rows or (issue is not None and rows[0]["issue"] != issue):
        raise HTTPException(404)
    return dict(
        post(rows[0]),
        history=[post(r) for r in rows[1:] if r["lang"] == rows[0]["lang"]],
    )


@router.get("/api/v1/news")
def news(request: Request):
    with db() as c:
        return find(c, request.query_params)


@router.get("/api/v1/news/{id}")
def one(id: int, lang: str = "", issue: int | None = None):
    with db() as c:
        return detail(c, id, lang, issue)


@router.get("/api/v1/digests")
def digests(request: Request):
    with db() as c:
        return find(c, request.query_params, True)


@router.get("/rss.xml")
def rss():
    with db() as c:
        root = ET.Element("rss", version="2.0")
        channel = ET.SubElement(root, "channel")
        base = get(c, "public") or "http://127.0.0.1:8787"
        for k, v in [
            ("title", get(c, "brand", "NewsHub")),
            ("link", base),
            ("description", get(c, "caption") or "Лента новостей"),
        ]:
            ET.SubElement(channel, k).text = v
        for p in find(c, {})["items"]:
            item = ET.SubElement(channel, "item")
            ET.SubElement(item, "title").text = p["title"]
            ET.SubElement(item, "description").text = p["body"]
            ET.SubElement(item, "link").text = f"{base}/news/{p['id']}"
            ET.SubElement(item, "pubDate").text = format_datetime(
                datetime.fromtimestamp(p["published"], timezone.utc)
            )
        return Response(
            ET.tostring(root, encoding="utf-8", xml_declaration=True),
            media_type="application/rss+xml",
        )


@router.get("/")
@router.get("/archive")
@router.get("/news/{id}")
def reader(request: Request, id: int | None = None, issue: int | None = None):
    from .main import render

    q = request.query_params
    archive = request.url.path == "/archive"
    with db() as c:
        item = detail(c, id, q.get("lang", ""), issue) if id is not None else None
        edition = None
        if issue is not None and not archive:
            edition = c.execute(
                """select i.id,i.at,count(*) n from issues i
                join posts p on p.issue=i.id where i.id=? group by i.id""",
                (issue,),
            ).fetchone()
            if not edition:
                raise HTTPException(404)
        brand = get(c, "brand", "NewsHub")
        opts = {
            k: [
                r[0]
                for r in c.execute("select distinct " + k + " from posts order by 1")
            ]
            for k in ["region", "topic", "lang"]
        }
        return render(
            request,
            "reader",
            brand_name=brand,
            badge=get(c, "badge", ""),
            caption=get(c, "caption", ""),
            title=item["title"]
            if item
            else f"{brand} · Выпуск №{issue}"
            if edition
            else brand,
            edition=edition,
            public=get(c, "public", ""),
            article=item,
            q=q,
            opts=opts,
            archive=archive,
            **(find(c, q, archive) if not item else {}),
        )
