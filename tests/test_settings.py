from fastapi.testclient import TestClient

from app import ai
from app.db import db, digest, get, now
from app.main import app


def test_site_identity_and_versions():
    base = "http://localhost"
    with TestClient(app, base_url=base, headers={"Origin": base}) as client:
        with db() as c:
            c.execute(
                "insert into sessions values(?,?)", (digest("fixture"), now() + 60)
            )
        client.cookies.set("hub", "fixture")
        form = dict(
            action="settings",
            tab="settings",
            brand="Пресса",
            badge="П",
            caption="Тестовый выпуск",
            zone="Europe/Kyiv",
            language="ru",
            focus="Мир",
            public="",
        )
        assert "Сохранено" in client.post("/admin", data=form).text
        assert "Тестовый выпуск" in client.get("/").text
        assert "Тестовый выпуск" not in client.get("/admin").text
        fields = {
            k: v
            for k, v in ai.DEFAULT.items()
            if k not in ("enabled", "json_mode", "prompts")
        }
        fields.update(ai.PROMPTS)
        fields.update(summary="Конспект", action="ai", tab="ai")
        response = client.post("/admin", data=fields)
        assert "Подставить в форму" in response.text
        with db() as c:
            versions = get(c, "prompt_versions")
            assert list(versions) == ["summary"]
            assert versions["summary"][0]["text"] == ai.PROMPTS["summary"]


def test_no_local_ai_budgets_or_quota_inputs():
    base = "http://localhost"
    with TestClient(app, base_url=base, headers={"Origin": base}) as client:
        with db() as c:
            c.execute(
                "insert into sessions values(?,?)", (digest("fixture"), now() + 60)
            )
        client.cookies.set("hub", "fixture")
        fields = dict(
            ai.PROMPTS,
            action="ai",
            tab="ai",
            model="auto",
            base="https://example.org/v1",
            minimum="45",
            daily="1",
            monthly="2",
            day_tokens="3",
            month_tokens="4",
        )
        response = client.post("/admin", data=fields)
        assert "Сохранено" in response.text
        with db() as c:
            config = get(c, "ai")
            assert config["minimum"] == 45
            for name in ["daily", "monthly", "day_tokens", "month_tokens"]:
                assert name not in config
                assert f'name="{name}"' not in response.text


def test_catalog_and_edits_preserve_gateway_backoff(monkeypatch):
    from app.db import put

    async def catalog(*args):
        return {"data": [{"id": "auto"}]}

    monkeypatch.setattr(ai, "request", catalog)
    base = "http://localhost"
    with TestClient(app, base_url=base, headers={"Origin": base}) as client:
        until = now() + 400
        with db() as c:
            c.execute(
                "insert into sessions values(?,?)", (digest("fixture"), now() + 60)
            )
            put(c, "ai", dict(ai.DEFAULT, model="auto"))
            put(c, "ai_status", "429")
            put(c, "cooldown", until)
        client.cookies.set("hub", "fixture")
        response = client.post("/admin", data={"tab": "ai", "action": "probe"})
        assert "Модель найдена" in response.text
        response = client.post(
            "/admin",
            data=dict(
                ai.PROMPTS,
                tab="ai",
                action="ai",
                model="auto",
                base=ai.DEFAULT["base"],
                minimum="40",
            ),
        )
        assert "Следующая попытка" in response.text
        with db() as c:
            assert get(c, "ai_status") == "429"
            assert get(c, "cooldown") == until
