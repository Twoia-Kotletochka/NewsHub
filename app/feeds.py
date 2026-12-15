import asyncio
import calendar
import csv
import io
import ipaddress
import random
import re
import socket
import zlib
from html import unescape
from urllib.parse import unquote_plus, urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree as ET

import aiohttp
import brotli
import feedparser
from defusedxml import ElementTree as safe

from .db import db, log, now

FIELDS = "name url family country region topic lang priority minutes".split()
LIMIT = 4 * 1024 * 1024


def clean(x):
    return " ".join(re.sub(r"<[^>]{0,1024}>", " ", unescape(x or "")).split())


def public_ip(ip):
    a = ipaddress.ip_address(ip)
    if (
        not a.is_global
        or a.is_multicast
        or getattr(a, "ipv4_mapped", None)
        or a in ipaddress.ip_network("64:ff9b::/96")
    ):
        raise ValueError("Недоступный адрес")
    return True


def url(value):
    if not value or len(value) > 2048 or re.search(r"[\s\\\x00-\x1f]", value):
        raise ValueError("URL")
    p = urlsplit(value)
    if (
        p.scheme not in ("http", "https")
        or p.username is not None
        or p.port not in (None, 80, 443)
        or not p.hostname
        or "%" in p.hostname
    ):
        raise ValueError("URL")
    try:
        a = ipaddress.ip_address(p.hostname)
    except ValueError:
        try:
            socket.inet_aton(p.hostname)
        except OSError:
            if "." not in p.hostname:
                raise ValueError("Домен")
        else:
            raise ValueError("IP")
    else:
        public_ip(str(a))
    return urlunsplit((p.scheme, p.netloc.lower(), p.path or "/", p.query, ""))


def canonical(link):
    p = urlsplit(url(link))
    q = "&".join(
        t
        for t in p.query.split("&")
        if not re.match(
            r"^(utm_\w+|fbclid|gclid|mc_cid|mc_eid)=", unquote_plus(t), re.I
        )
    )
    if re.search(
        r"(^|&)([^=]*(?:token|secret|key|auth|sign|session|pass)[^=]*|sig)=",
        unquote_plus(q),
        re.I,
    ):
        raise ValueError("Закрытый URL")
    return p._replace(query=q).geturl()


class Resolver(aiohttp.ThreadedResolver):
    async def resolve(self, *args, **kw):
        answers = await super().resolve(*args, **kw)
        for a in answers:
            public_ip(a["host"])
        return answers


def source(row):
    link = url(row.get("url") or row.get("feed_url") or row.get("xmlUrl"))
    if urlsplit(link).query:
        canonical(link)
        for pair in urlsplit(link).query.split("&"):
            if pair != "rss" and not re.fullmatch(
                r"(lang|category|_format|feed|id|format|type|section|page|limit|output|cat)=[\w.,-]{1,48}",
                pair,
                re.I,
            ):
                raise ValueError("Нужна общедоступная лента")
    name = (
        row.get("name")
        or row.get("outlet")
        or row.get("text")
        or urlsplit(link).hostname
    )
    topic = (row.get("topic") or "Общие")[:60].strip()
    return dict(
        name=name[:120],
        url=link,
        family=(row.get("family") or row.get("source_family_hint") or name)[:120],
        country=(row.get("country") or row.get("editorial_country") or "")[:40],
        region=(row.get("region") or row.get("coverage") or "Мир")[:80],
        topic="IT" if topic.casefold() in ("it", "ит") else topic.capitalize(),
        lang=(row.get("lang") or row.get("language") or "und")[:12],
        priority=max(-20, min(20, int(row.get("priority") or 0))),
        minutes=max(5, min(1440, int(row.get("minutes") or 15))),
    )


def catalog(c, data):
    text = data.decode("utf-8-sig")
    rows = (
        [
            n.attrib
            for n in safe.fromstring(text, forbid_dtd=True).iter("outline")
            if "xmlUrl" in n.attrib
        ]
        if text.lstrip().startswith("<")
        else csv.DictReader(io.StringIO(text))
    )
    seen = {r[0] for r in c.execute("select url from feeds")}
    found = []
    for i, r in enumerate(rows):
        if i >= 1000:
            raise ValueError("Слишком много строк")
        try:
            item = source(r)
        except (ValueError, TypeError, AttributeError):
            found.append(dict(error="Ошибка", name=f"Строка {i + 1}"))
            continue
        if item["url"] in seen:
            item["error"] = "Повтор"
        seen.add(item["url"])
        found.append(item)
    return found


def save(c, s, id=0):
    values = [s[k] for k in FIELDS]
    if id:
        c.execute(
            "update feeds set "
            + ",".join(k + "=?" for k in FIELDS)
            + ",etag=null,modified=null,due=0 where id=?",
            values + [id],
        )
    else:
        c.execute(
            "insert or ignore into feeds("
            + ",".join(FIELDS)
            + ",due) values(?,?,?,?,?,?,?,?,?,?)",
            values + [now() + random.randint(0, 90)],
        )


def export(c, fmt):
    rows = list(c.execute("select * from feeds"))
    if fmt == "opml":
        root = ET.Element("opml", version="2.0")
        body = ET.SubElement(root, "body")
        for r in rows:
            ET.SubElement(
                body,
                "outline",
                type="rss",
                text=r["name"],
                xmlUrl=r["url"],
                **{k: str(r[k]) for k in FIELDS[2:]},
            )
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(FIELDS)
    for r in rows:
        writer.writerow(
            [
                (
                    "'"
                    if re.match(r"\s*[=+@-]", str(r[k])) and isinstance(r[k], str)
                    else ""
                )
                + str(r[k])
                for k in FIELDS
            ]
        )
    return out.getvalue().encode("utf-8-sig")


async def read_feed(stream, encoding):
    if encoding == "br":
        decoder = brotli.Decompressor()
    elif encoding in ("gzip", "deflate"):
        decoder = zlib.decompressobj(47)
    elif encoding == "identity":
        decoder = None
    else:
        raise ValueError("Неизвестное сжатие RSS")

    data = bytearray()
    size = 0
    async for chunk in stream.iter_chunked(65536):
        size += len(chunk)
        if size > LIMIT:
            raise ValueError("Превышен размер RSS")
        if encoding == "br":
            data.extend(decoder.process(chunk, LIMIT + 1 - len(data)))
            if not decoder.can_accept_more_data():
                raise ValueError("Превышен размер RSS")
        elif decoder:
            data.extend(decoder.decompress(chunk, LIMIT + 1 - len(data)))
        else:
            data.extend(chunk)
        if len(data) > LIMIT:
            raise ValueError("Превышен размер RSS")
    if decoder and not (decoder.is_finished() if encoding == "br" else decoder.eof):
        raise ValueError("Неполная лента RSS")
    return bytes(data)


async def fetch(client, feed):
    link = feed["url"]
    headers = {
        k: feed[f]
        for k, f in [("If-None-Match", "etag"), ("If-Modified-Since", "modified")]
        if feed.get(f)
    }
    for _ in range(5):
        async with client.get(url(link), headers=headers, allow_redirects=False) as r:
            if r.status == 304:
                return None, {}
            if r.status in (301, 302, 303, 307, 308):
                link = urljoin(link, r.headers["Location"])
                continue
            r.raise_for_status()
            encoding = r.headers.get("Content-Encoding", "identity").lower().strip()
            return await read_feed(r.content, encoding), r.headers
    raise ValueError()


def feed_date(value):
    return calendar.timegm(value) if value else None


def parse(data, base):
    if re.search(b"<!ENTITY", data.replace(b"\0", b""), re.I):
        raise ValueError()
    result = feedparser.parse(io.BytesIO(data), resolve_relative_uris=False)
    if not result.version or (result.bozo and not result.entries):
        raise ValueError()
    entries = []
    for e in result.entries[:500]:
        if not e.get("title") or not e.get("link"):
            continue
        try:
            link = canonical(urljoin(base, e.link))
        except ValueError:
            continue

        entries.append(
            dict(
                guid=e.get("id", link)[:2048],
                url=link,
                title=clean(e.title)[:400],
                body=clean(e.get("summary", ""))[:1200],
                published=feed_date(e.get("published_parsed")),
                modified=feed_date(e.get("updated_parsed")),
            )
        )
    return entries


async def collect():
    from .events import ingest

    with db() as c:
        rows = [
            dict(r)
            for r in c.execute(
                "select * from feeds where state='on' and due<=? order by due limit 300",
                (now(),),
            )
        ]
    if not rows:
        return
    sem = asyncio.Semaphore(4)

    async def poll(f):
        async with sem:
            try:
                async with asyncio.timeout(35):
                    data, h = await fetch(client, f)
                items = (
                    await asyncio.to_thread(parse, data, f["url"])
                    if data is not None
                    else []
                )
                with db() as c:
                    if not c.execute(
                        "select 1 from feeds where id=? and state='on' and url=?",
                        (f["id"], f["url"]),
                    ).fetchone():
                        return
                    n = sum(ingest(c, f, i) for i in items)
                    delay = max(
                        f["minutes"] * 60,
                        int(
                            (
                                re.search(r"max-age=(\d+)", h.get("Cache-Control", ""))
                                or [None, 0]
                            )[1]
                        ),
                    )
                    c.execute(
                        "update feeds set due=?,success=?,count=?,fresh=?,failures=0,error=null,etag=?,modified=? where id=?",
                        (
                            now() + min(86400, delay) + random.randrange(45),
                            now(),
                            len(items) if data is not None else f["count"],
                            n,
                            h.get("ETag", f["etag"]),
                            h.get("Last-Modified", f["modified"]),
                            f["id"],
                        ),
                    )
            except Exception as e:
                err = (
                    f"HTTP {e.status}"
                    if isinstance(e, aiohttp.ClientResponseError)
                    else type(e).__name__
                )
                retry = (
                    e.headers.get("Retry-After", "")
                    if isinstance(e, aiohttp.ClientResponseError)
                    else ""
                )
                with db() as c:
                    delay = max(
                        60 * 2 ** min(f["failures"], 9),
                        f["minutes"] * 60,
                        int(retry) if retry.isdigit() else 0,
                    )
                    c.execute(
                        "update feeds set error=?,failures=failures+1,due=? where id=?",
                        (err, now() + delay, f["id"]),
                    )
                    log(c, "RSS", f"#{f['id']} {err}")

    async with aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(resolver=Resolver(), limit=4, limit_per_host=1),
        cookie_jar=aiohttp.DummyCookieJar(),
        auto_decompress=False,
        headers={"Accept-Encoding": "gzip, deflate, br", "User-Agent": "NewsHub/1.0"},
    ) as client:
        await asyncio.gather(*(poll(r) for r in rows))
