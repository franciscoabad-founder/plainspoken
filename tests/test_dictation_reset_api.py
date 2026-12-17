"""POST /api/dictation/reset: el `ok` que ve la UI tiene que reflejar la
verificacion real del listener, no solo que el thread de pynput siga vivo.

Antes de esto, `ok` se calculaba con `listener_alive`, que se pone en True al
arrancar el thread y pynput nunca lo limpia solo - exactamente el caso que
"Reiniciar dictado" existe para arreglar (Windows suelta el hook sin que el
thread se entere). Con esto, `ok` depende de `listener_verified`.
"""

import pathlib
import sys
import tempfile

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import config


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", pathlib.Path(tempfile.mkdtemp()) / "t.db")
    monkeypatch.setattr(config, "_cache", {**config._DEFAULTS, "brain_webhook_url": ""})

    from fastapi.testclient import TestClient
    import web.api as api
    from db.models import init_db
    api.Session = init_db(str(config.DB_PATH))

    return TestClient(api.app, raise_server_exceptions=False), api


def test_reset_ok_true_when_verified(client, monkeypatch):
    c, api = client
    import app.dictation as dictation

    monkeypatch.setattr(dictation, "reset_dictation", lambda: {
        "listener_alive": True, "listener_verified": True, "listener_error": None,
        "hotkey": "ctrl+alt",
    })

    r = c.post("/api/dictation/reset")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_reset_ok_false_when_alive_but_unverified(client, monkeypatch):
    """El caso central: el thread esta vivo (listener_alive=True) pero la
    tecla de prueba no llego. La UI no puede mostrar exito aca."""
    c, api = client
    import app.dictation as dictation

    monkeypatch.setattr(dictation, "reset_dictation", lambda: {
        "listener_alive": True, "listener_verified": False, "listener_error": None,
        "hotkey": "ctrl+alt",
    })

    r = c.post("/api/dictation/reset")
    assert r.status_code == 200
    assert r.json()["ok"] is False


def test_reset_ok_false_when_listener_creation_failed(client, monkeypatch):
    c, api = client
    import app.dictation as dictation

    monkeypatch.setattr(dictation, "reset_dictation", lambda: {
        "listener_alive": False, "listener_verified": False,
        "listener_error": "no se pudo crear el hook",
    })

    r = c.post("/api/dictation/reset")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["status"]["listener_error"]


def test_reset_endpoint_surfaces_status_payload_untouched(client, monkeypatch):
    """El endpoint no debe filtrar ni transformar el resto del status: la UI
    lo usa para el mensaje detallado (hotkey, was_recording, etc)."""
    c, api = client
    import app.dictation as dictation

    fake_status = {
        "listener_alive": True, "listener_verified": True, "listener_error": None,
        "hotkey": "ctrl+alt", "was_recording": True,
    }
    monkeypatch.setattr(dictation, "reset_dictation", lambda: dict(fake_status))

    r = c.post("/api/dictation/reset")
    assert r.json()["status"] == fake_status
