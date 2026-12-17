"""La minuta que no se puede generar tiene que fallar con un error JSON limpio.

Si la excepcion de Ollama sale como un 500 crudo de Starlette, el navegador
recibe el status pero nunca termina de leer el body: el `await res.json()` del
frontend queda colgado y el boton "Regenerar" se muere en "Generando...".
"""

import pathlib
import sys
import tempfile

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import config


@pytest.fixture
def client(monkeypatch):
    """App con DB temporal propia; nunca toca db/flow.db."""
    monkeypatch.setattr(config, "DB_PATH", pathlib.Path(tempfile.mkdtemp()) / "t.db")
    monkeypatch.setattr(config, "_cache", {**config._DEFAULTS, "brain_webhook_url": ""})

    from fastapi.testclient import TestClient
    import web.api as api
    from db.models import Meeting

    # La app se importa una sola vez por sesion de tests: reapuntar su Session
    # a la DB temporal de este test.
    from db.models import init_db
    api.Session = init_db(str(config.DB_PATH))

    session = api.Session()
    session.add(Meeting(title="R", status="completed", transcript="[Yo] hola",
                        live_notes="- una nota"))
    session.commit()
    session.close()
    return TestClient(api.app, raise_server_exceptions=False), api


def test_ollama_caido_devuelve_503_con_detalle(client, monkeypatch):
    c, api = client

    async def boom(*a, **kw):
        raise ConnectionError("All connection attempts failed")

    monkeypatch.setattr(api.llm_service, "generate_summary_async", boom)

    r = c.post("/api/meetings/1/regenerate-summary", json={})
    assert r.status_code == 503
    body = r.json()
    assert "detail" in body, "el frontend necesita un JSON con detail para mostrar el error"
    assert "Ollama" in body["detail"]


def test_reunion_sin_transcript_devuelve_400(client):
    c, api = client
    session = api.Session()
    from db.models import Meeting
    session.add(Meeting(title="vacia", status="completed"))
    session.commit()
    session.close()

    r = c.post("/api/meetings/2/regenerate-summary", json={})
    assert r.status_code == 400
    assert "detail" in r.json()


def test_minuta_ok_devuelve_el_texto(client, monkeypatch):
    c, api = client
    captured = {}

    async def fake(source, focus=None, notes=None, template_name=None):
        captured.update(source=source, notes=notes, template_name=template_name)
        return "## Minuta\n- listo"

    monkeypatch.setattr(api.llm_service, "generate_summary_async", fake)

    r = c.post("/api/meetings/1/regenerate-summary", json={"template": "minuta_1a1"})
    assert r.status_code == 200
    assert r.json()["summary"].startswith("## Minuta")
    # Las notas escritas a mano tienen que llegar al prompt.
    assert captured["notes"] == "- una nota"
    assert captured["template_name"] == "minuta_1a1"
