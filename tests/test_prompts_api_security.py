"""El endpoint que guarda plantillas de prompt no debe permitir escribir
fuera de prompts/ (path traversal -> escritura arbitraria de archivos).

Regresion: `PUT /api/prompts/{name}` hacia `PROMPTS_DIR / f"{name}.txt"` sin
validar `name`, asi que un `name` como "../../algo" escribia un .txt en
cualquier parte del disco. Encontrado por auditoria externa (Antigravity +
Jules) sobre la copia publica.
"""

import pathlib
import sys
import tempfile

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import config


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DB_PATH", pathlib.Path(tempfile.mkdtemp()) / "t.db")
    monkeypatch.setattr(config, "_cache", {**config._DEFAULTS, "brain_webhook_url": ""})
    # Directorio de prompts aislado, para no tocar los del repo.
    prompts_dir = tmp_path / "prompts"
    prompts_dir.mkdir()
    monkeypatch.setattr(config, "PROMPTS_DIR", prompts_dir)

    from fastapi.testclient import TestClient
    from db.models import init_db
    import web.api as api
    api.Session = init_db(str(config.DB_PATH))
    return TestClient(api.app, raise_server_exceptions=False), prompts_dir


def test_nombre_valido_escribe_en_prompts(client):
    c, prompts_dir = client
    r = c.put("/api/prompts/minuta", json={"content": "hola"})
    assert r.status_code == 200
    assert (prompts_dir / "minuta.txt").read_text(encoding="utf-8") == "hola"


@pytest.mark.parametrize("bad_name", [
    "../evil",
    "..%2Fevil",
    "sub/dir",
    "with space",
    "dots..dots",
    "",
])
def test_nombre_con_traversal_o_invalido_es_rechazado(client, bad_name):
    c, prompts_dir = client
    r = c.put(f"/api/prompts/{bad_name}", json={"content": "pwned"})
    # 400 (rechazado por validacion) o 404/405 (la ruta ni matchea) - nunca 200.
    assert r.status_code != 200
    # Y nada se escribio fuera de prompts/.
    parent = prompts_dir.parent
    assert not (parent / "evil.txt").exists()
