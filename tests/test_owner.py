import pytest
from fastapi.testclient import TestClient

from app.db import backup, code, db
from app.main import app


def test_login():
    base = "http://localhost"
    with TestClient(app, base_url=base) as client:
        with db() as c:
            key = code(c)
        assert client.post("/admin/login").status_code == 403
        r = client.post(
            "/admin/login",
            data=dict(password="temporary-test-only", code=key),
            headers={"origin": base},
            follow_redirects=False,
        )
        assert r.status_code == 303
    with TestClient(app, base_url=base):
        with db() as c:
            with pytest.raises(ValueError):
                code(c)
            assert backup(c).exists()
