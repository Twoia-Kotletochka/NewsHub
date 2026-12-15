import json

import pytest
from fastapi.testclient import TestClient

from app import telegram
from app.db import db, digest, get, now, put, rule, seal
from app.main import app


@pytest.fixture
def owner():
    base = "http://localhost"
    with TestClient(app, base_url=base, headers={"Origin": base}) as client:
        with db() as c:
            c.execute(
                "insert into sessions values(?,?)", (digest("fixture"), now() + 60)
            )
            c.execute(
                "insert into targets(name,chat,rule) values('Канал','-42',?)",
                (json.dumps(dict(rule(), signature="Подпись")),),
            )
            put(c, "bot", seal("1:fixture"))
        client.cookies.set("hub", "fixture")
        yield client


def test_check_and_preview_without_delivery(owner, monkeypatch):
    calls = []

    async def call(method, **params):
        calls.append(method)
        return dict(
            getMe=dict(id=1, is_bot=True, username="fixture_bot"),
            getWebhookInfo=dict(url=""),
            getChat=dict(type="channel", id=-42, title="Лента"),
            getChatMember=dict(status="administrator", can_post_messages=True),
        )[method]

    monkeypatch.setattr(telegram, "call", call)
    with db() as c:
        payload = dict(title="<b>Заголовок</b>", body="Текст", region="Мир")
        c.execute(
            "insert into posts(event,at,lang,payload) values(1,?,'ru',?)",
            (now(), json.dumps(payload)),
        )
    page = owner.post("/admin", data=dict(tab="tg", action="verify", id=2)).text
    assert "@fixture_bot" in page and "1:fixture" not in page
    assert "Права подтверждены" in page and "Включить доставку" not in page
    assert "&lt;b&gt;Заголовок&lt;/b&gt;" in page and "Подпись" in page
    trial = owner.post("/admin", data=dict(tab="tg", action="trial", id=2))
    assert "Пробный цикл · Канал" in trial.text
    assert (
        "Для запуска нужны"
        in owner.post("/admin", data=dict(tab="tg", action="enable", id=2)).text
    )
    assert calls == ["getMe", "getWebhookInfo", "getChat", "getChatMember"]
    with db() as c:
        target = c.execute("select * from targets where id=2").fetchone()
        assert target["verified"] and not target["active"]
        for table in ("jobs", "parts", "issues"):
            assert not c.execute(f"select 1 from {table}").fetchone()


def test_failed_check_and_stale_identity(owner, monkeypatch):
    async def call(method, **params):
        if method == "getMe":
            return {"is_bot": True, "id": 1}
        if method == "getWebhookInfo":
            return {"url": ""}
        raise telegram.Failure(403)

    monkeypatch.setattr(telegram, "call", call)
    with db() as c:
        c.execute("update targets set verified=1 where id=2")
    form = dict(tab="tg", action="verify", id=2)
    assert "Поиск получателя · HTTP 403" in owner.post("/admin", data=form).text
    assert "Webhook отсутствует" in owner.get("/admin?tab=tg").text
    with db() as c:
        assert not c.execute("select verified from targets where id=2").fetchone()[0]

    async def changed(bot_check, chat):
        with db() as c:
            telegram.configure(c, "edit_target", dict(name="Другой", chat="-43"), 2)
        return dict(at=now(), username="old_bot")

    monkeypatch.setattr(telegram, "inspect_bot", changed)
    page = owner.post("/admin", data=form).text
    assert "Получатель изменился" in page and "old_bot" not in page
    assert "HTTP 403" not in page


def test_target_lifecycle(owner):
    with db() as c:
        c.execute("update targets set active=1,verified=1 where id=2")
        put(c, "polling", True)
        put(c, "tg_check:2", {"title": "Старое название"})
        telegram.configure(c, "tg", dict(admins="", token="2:replacement"), 0)
        assert not get(c, "polling") and not get(c, "tg_check:2")
        assert tuple(
            c.execute("select active,verified from targets where id=2").fetchone()
        ) == (0, 0)
        with pytest.raises(telegram.CheckError, match="уже в списке"):
            telegram.configure(c, "target", dict(chat="-42", name="Повтор"), 0)
        c.execute("insert into drafts(targets) values('[2]')")
        with pytest.raises(telegram.CheckError, match="черновиками"):
            telegram.configure(c, "remove_target", {}, 2)
        with pytest.raises(telegram.CheckError, match="черновиками"):
            telegram.configure(c, "edit_target", dict(chat="-43", name="Другой"), 2)
        telegram.configure(c, "edit_target", dict(chat="-42", name="Обновление"), 2)
        c.execute("delete from drafts")
        telegram.configure(c, "remove_target", {}, 2)
        assert c.execute("select count(*) from targets").fetchone()[0] == 1


def test_views_and_filters(owner):
    with db() as c:
        c.execute("insert into feeds(name,failures) values('Первая',1),('Вторая',0)")
        c.execute(
            "insert into issues(target,title,at,lang) values(1,'Вестник',?,'ru')",
            (now(),),
        )
        c.execute("insert into events(title,version) values('Новость',2)")
        c.execute(
            """insert into jobs(target,event,version,state,due,payload)
            values(1,1,1,'review',?,'{}'),(2,1,2,'queued',?,'{"title":"Отложено"}')""",
            (now(), now() + 600),
        )
        c.execute(
            "insert into log(at,kind,message) values(?,'Отбор','Отобрано'),(?,'ИИ','Запрос начат')",
            (now(), now()),
        )
    page = owner.get("/admin?tab=sources&status=errors&find=ПЕР").text
    assert "Первая" in page and "Вторая" not in page
    assert "Вестник" in owner.get("/admin?tab=issues").text
    page = owner.get("/admin?tab=schedule").text
    assert (
        "Отложено" in page and "Основной график" in page and "Пробное время" not in page
    )
    page = owner.get("/admin?tab=stats&kind=Отбор").text
    assert "Материалы обновились" in page
    assert "Отобрано" in page and "Запрос начат" not in page


def test_draft_protected_in_queue(owner):
    with db() as c:
        c.execute("insert into drafts(id,title,targets) values(1,'Тест','[1]')")
        c.execute(
            """insert into jobs(target,state,payload) values(1,'queued','{"draft":1}')"""
        )
    data = dict(tab="issues", action="delete_draft", id=1)
    assert "незавершённые публикации" in owner.post("/admin", data=data).text
    with db() as c:
        c.execute("update jobs set state='sent'")
    assert "Черновик удалён" in owner.post("/admin", data=data).text
    with db() as c:
        assert not c.execute("select 1 from drafts").fetchone()
        assert c.execute("select 1 from jobs where state='sent'").fetchone()


def test_telegram_diagnostics_separate_permissions_queue_and_delivery(owner):
    with db() as c:
        c.execute(
            "update targets set verified=1,rule=json_set(rule,'$.quiet','') where id=2"
        )
    page = owner.get("/admin?tab=tg").text
    assert "выключены на сервере" in page and "Получатель выключен" in page
    assert "Попыток отправки ещё не было" in page and "Очередь · 0" in page
    assert 'value="enable"' not in page
    with db() as c:
        c.execute("update targets set active=1 where id=2")
        c.execute(
            "insert into jobs(target,state,due) values(2,'queued',?)", (now() + 600,)
        )
        c.execute("insert into issues(target,at) values(2,?)", (now(),))
        c.execute(
            "insert into parts(issue,state,attempts) values(1,'sent',1),(1,'unknown',1),(1,'pending',0)"
        )
    page = owner.get("/admin?tab=tg").text
    assert "Отправка выключена на сервере" in page and "Очередь · 1" in page
    assert "Доставлено частей · 1" in page and "Частей в обработке · 1" in page
    assert "Ошибки или истёк срок · 1" in page
