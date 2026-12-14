import asyncio
import os
import secrets
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import admin, reader
from .db import db, digest, get, init, log, now, put
from .runtime import workers


@asynccontextmanager
async def lifespan(app):
    init()
    tasks = [asyncio.create_task(job()) for job in workers()]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
hosts = ["localhost", "127.0.0.1", os.getenv("NEWSHUB_BIND", "127.0.0.1")]
app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="app/templates")
rates = defaultdict(deque)


def limited(key, max_count):
    q = rates[key]
    while q and q[0] <= now() - 60:
        q.popleft()
    if len(q) >= max_count:
        return True
    q.append(now())
    return False


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    if request.method == "POST":
        if request.headers.get("origin") != str(request.base_url).rstrip("/"):
            return PlainTextResponse("Origin", 403)
        if (
            not request.headers.get("content-length", "").isdigit()
            or int(request.headers["content-length"]) > 1048576
            or "transfer-encoding" in request.headers
        ):
            return PlainTextResponse("Лимит 1 МБ", 413)
    if path.startswith("/admin"):
        if request.url.hostname not in hosts:
            return PlainTextResponse("", 403)
        if path != "/admin/login":
            with db() as c:
                if not c.execute(
                    "select 1 from sessions where id=? and expires>?",
                    (digest(request.cookies.get("hub", "")), now()),
                ).fetchone():
                    return RedirectResponse("/admin/login", 303)
    if path.startswith("/api/"):
        with db() as c:
            key = get(c, "read_key")
        if key and not secrets.compare_digest(
            digest(request.headers.get("authorization", "").removeprefix("Bearer ")),
            key,
        ):
            return PlainTextResponse("", 401)
        if limited(request.client.host, 90):
            return PlainTextResponse("", 429)
    try:
        response = await call_next(request)
    except Exception as exc:
        with db() as c:
            log(c, "HTTP", type(exc).__name__)
        return PlainTextResponse("Внутренняя ошибка", 500)
    response.headers.update(
        {
            "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "same-origin",
            "Cache-Control": "no-store"
            if path.startswith(("/admin", "/api"))
            else "public, max-age=30",
        }
    )
    return response


def render(req, name, **ctx):
    with db() as c:
        tz = ZoneInfo(get(c, "zone", "Europe/Kyiv"))

    def stamp(t, fmt="%d.%m · %H:%M"):
        return datetime.fromtimestamp(t, tz).strftime(fmt) if t else "—"

    return templates.TemplateResponse(
        req, name + ".html", dict(stamp=stamp, now=now(), **ctx)
    )


@app.get("/health")
def health():
    return {"ok": True}


@app.api_route("/admin/login", methods=["GET", "POST"])
async def login(request: Request, reset: bool = False):
    with db() as c:
        password = get(c, "password")
    setup = not password or reset
    error = ""
    if request.method == "POST":
        if limited("login", 8):
            raise HTTPException(429)
        f = await request.form()
        pw = f.get("password", "")
        hasher = PasswordHasher()
        good = False
        with db() as c:
            if setup:
                h, expires = get(c, "code", ["", 0])
                good = (
                    expires > now()
                    and secrets.compare_digest(h, digest(f.get("code", "")))
                    and 12 <= len(pw) <= 256
                )
                if good:
                    put(c, "password", hasher.hash(pw))
                    put(c, "code", None)
                    c.execute("delete from sessions")
            elif len(pw) <= 256:
                try:
                    good = hasher.verify(password, pw)
                except VerifyMismatchError:
                    pass
            if good:
                sid = secrets.token_urlsafe(32)
                c.execute("delete from sessions where expires<=?", (now(),))
                c.execute(
                    "insert into sessions values(?,?)", (digest(sid), now() + 86400)
                )
                log(c, "Вход", "Владелец")
                response = RedirectResponse(
                    "/admin?tab=setup" if setup and not get(c, "ready") else "/admin",
                    303,
                )
                response.set_cookie(
                    "hub",
                    sid,
                    httponly=True,
                    samesite="strict",
                    secure=request.url.scheme == "https",
                    max_age=86400,
                )
                return response
            error = "Проверьте пароль или срок действия кода"
    return render(request, "login", setup=setup, reset=reset, error=error)


@app.post("/admin/logout")
def logout(request: Request):
    with db() as c:
        c.execute(
            "delete from sessions where id=?", (digest(request.cookies.get("hub", "")),)
        )
    return RedirectResponse("/admin/login", 303)


app.include_router(admin.router)
app.include_router(reader.router)
