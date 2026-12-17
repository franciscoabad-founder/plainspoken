"""GET /api/home - el endpoint que alimenta la pantalla Home."""

import pathlib
import sys
import tempfile
from datetime import datetime, timezone

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import config


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", pathlib.Path(tempfile.mkdtemp()) / "t.db")
    monkeypatch.setattr(config, "_cache", {**config._DEFAULTS, "brain_webhook_url": ""})

    from fastapi.testclient import TestClient
    from db.models import init_db, Dictation, Meeting
    import web.api as api
    api.Session = init_db(str(config.DB_PATH))

    session = api.Session()
    session.add(Dictation(text="hola mundo", word_count=2, created_at=datetime.now(timezone.utc)))
    session.add(Meeting(title="Sync semanal", duration_seconds=600, status="completed",
                        created_at=datetime.now(timezone.utc)))
    session.commit()
    session.close()

    return TestClient(api.app, raise_server_exceptions=False), api


def test_get_home_returns_stats_and_activity(client):
    c, _ = client
    r = c.get("/api/home")
    assert r.status_code == 200
    body = r.json()
    assert body["stats"]["words_dictated_week"] == 2
    assert body["stats"]["meeting_minutes_week"] == 10.0
    assert body["stats"]["day_streak"] == 1
    assert len(body["activity"]) == 2
    types = {a["type"] for a in body["activity"]}
    assert types == {"dictation", "meeting"}
    for item in body["activity"]:
        assert "id" in item, "loadHome() usa item.id para el click handler"
        assert "preview" in item, "loadHome() usa item.preview para el texto de la fila"
        assert "timestamp" in item, "loadHome() usa item.timestamp para la fecha"


def test_get_home_empty_db_returns_zeroed_stats(monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", pathlib.Path(tempfile.mkdtemp()) / "empty.db")
    monkeypatch.setattr(config, "_cache", {**config._DEFAULTS, "brain_webhook_url": ""})

    from fastapi.testclient import TestClient
    from db.models import init_db
    import web.api as api
    api.Session = init_db(str(config.DB_PATH))
    c = TestClient(api.app, raise_server_exceptions=False)

    r = c.get("/api/home")
    assert r.status_code == 200
    body = r.json()
    assert body["stats"] == {"words_dictated_week": 0, "meeting_minutes_week": 0.0, "day_streak": 0}
    assert body["activity"] == []


def test_get_home_db_error_devuelve_503_con_detalle(client, monkeypatch):
    c, api = client

    def boom(session):
        raise RuntimeError("DB error simulado")

    monkeypatch.setattr(api.home_stats, "day_streak", boom)

    r = c.get("/api/home")
    assert r.status_code == 503
    body = r.json()
    assert "detail" in body, "el frontend necesita un JSON con detail para mostrar el error"
