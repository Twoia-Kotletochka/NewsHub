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
