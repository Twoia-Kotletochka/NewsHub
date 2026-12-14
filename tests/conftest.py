import os

import pytest

os.environ.update(NEWSHUB_TELEGRAM="off", NEWSHUB_AI_KEY_FILE="")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    from app import db

    monkeypatch.setattr(db, "ROOT", tmp_path)
    monkeypatch.setattr(db, "FILE", tmp_path / "hub.db")
    monkeypatch.setattr(db, "KEY", tmp_path / "keys" / "master")
