"""Plantilla validada (6a) y chequeo de Origin en metodos que cambian estado (6c)."""

import pathlib
import tempfile

import pytest

import config
from app import recorder


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", pathlib.Path(tempfile.mkdtemp()) / "t.db")
    monkeypatch.setattr(config, "_cache", {**config._DEFAULTS, "brain_webhook_url": ""})
    monkeypatch.setattr(recorder, "_recording", False)
    from fastapi.testclient import TestClient
    import web.api as api
    from db.models import init_db, Meeting

    monkeypatch.setattr(api, "Session", init_db(str(config.DB_PATH)))
    s = api.Session()
    m = Meeting(title="x", status="completed", transcript="hola")
    s.add(m)
    s.commit()
    mid = m.id
    s.close()
    return TestClient(api.app, raise_server_exceptions=False), mid


@pytest.mark.parametrize("bad", ["../../secreto", "a/b", "..\\x", "a b", "x.txt"])
def test_regenerate_summary_rechaza_template_con_path(client, bad):
    c, mid = client
    r = c.post(f"/api/meetings/{mid}/regenerate-summary", json={"template": bad})
    assert r.status_code == 422


def test_put_meeting_y_start_recording_rechazan_template_invalido(client):
    c, mid = client
    assert c.put(f"/api/meetings/{mid}", json={"template": "../x"}).status_code == 422
    assert c.post("/api/meetings/start-recording",
                  json={"template": "../../x"}).status_code == 422


def test_template_valido_sigue_aceptandose(client):
    c, mid = client
    assert c.put(f"/api/meetings/{mid}", json={"template": "minuta_1a1"}).status_code == 200


def test_get_prompt_no_sale_de_prompts_dir(tmp_path, monkeypatch):
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "ok.txt").write_text("bien", encoding="utf-8")
    (tmp_path / "secreto.txt").write_text("PASSWORD", encoding="utf-8")
    monkeypatch.setattr(config, "PROMPTS_DIR", prompts)
    assert config.get_prompt("ok") == "bien"
    assert config.get_prompt("../secreto") == ""
    assert config.get_prompt(str(tmp_path / "secreto")) == ""
    assert config.get_prompt("a/../../secreto") == ""


def test_origin_ajeno_en_post_da_403(client):
    c, _ = client
    r = c.post("/api/meetings/pause", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = c.put("/api/settings", json={"language": "es"},
              headers={"Origin": "http://localhost:6000"})
    assert r.status_code == 403
    r = c.delete("/api/meetings/1", headers={"Origin": "null"})
    assert r.status_code == 403


def test_origin_local_sin_origin_y_get_pasan(client):
    c, _ = client
    port = config.get("web_port")
    # Origen propio (pywebview / sendBeacon): no es 403 (aqui 409 por no grabar).
    for origin in (f"http://localhost:{port}", f"http://127.0.0.1:{port}"):
        assert c.post("/api/meetings/pause", headers={"Origin": origin}).status_code == 409
    # Sin Origin (curl, urllib, run.py): pasa.
    assert c.post("/api/meetings/pause").status_code == 409
    # GET con origen ajeno no cambia estado: no se bloquea.
    assert c.get("/api/meetings/templates",
                 headers={"Origin": "https://evil.example"}).status_code == 200


def test_origin_extra_configurado_se_permite(client, monkeypatch):
    c, _ = client
    monkeypatch.setattr(config, "_cache", {**config._DEFAULTS,
                        "web_allowed_origins": ["http://100.1.2.3:5000"]})
    assert c.post("/api/meetings/pause",
                  headers={"Origin": "http://100.1.2.3:5000"}).status_code == 409
