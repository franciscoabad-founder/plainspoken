"""Fixtures globales de la suite.

El proveedor "chatgpt" guarda tokens en %APPDATA%\\Plainspoken. Si el usuario
real conecto su cuenta en esta maquina, cualquier test que pase por
GET /api/settings o el registry LLM podria leer esos tokens y pegarle a
OpenAI. Esta fixture apunta el store a un tmp_path y bloquea la red en los
transportes httpx del provider: ningun test toca la sesion ni la red real.
"""

import httpx
import pytest


def _no_network(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"Test intento pegarle a la red real: {request.method} {request.url}")


@pytest.fixture(autouse=True)
def _isolate_chatgpt(tmp_path, monkeypatch):
    from app.llm import chatgpt, chatgpt_auth

    monkeypatch.setattr(chatgpt_auth, "AUTH_DIR", tmp_path / "plainspoken_data")
    monkeypatch.setattr(chatgpt_auth, "_transport", httpx.MockTransport(_no_network))
    monkeypatch.setattr(chatgpt, "_transport", httpx.MockTransport(_no_network))
    monkeypatch.setattr(chatgpt, "_usage_limited_until", 0.0)
    monkeypatch.setattr(chatgpt_auth, "_login_state",
                        {"in_progress": False, "error": None, "thread": None})
    yield


# ---------------------------------------------------------------------------
# Brain: ningun test puede escribir en el brain real.
#
# Bug real (auditoria del 17-oct-2026): la pagina `reunion-flow-1` del brain
# tenia 72 versiones pisadas por la suite ("# R", minuta "- listo"). Causa:
# regenerate-summary dispara sync_meeting_to_brain_bg en un thread; el thread
# lee brain_webhook_url DESPUES de que el test restauro la config real
# (settings.json con la URL de produccion) y postea al webhook verdadero.
#
# Por eso el bloqueo es a nivel de MODULO y para toda la sesion (no un
# monkeypatch por test, que se restaura antes de que el thread corra).
# ---------------------------------------------------------------------------
from app import brain_sync as _brain_sync  # noqa: E402

BLOCKED_BRAIN_POSTS: list = []


def _blocked_brain_post(webhook_url, payload):
    BLOCKED_BRAIN_POSTS.append((webhook_url, (payload or {}).get("id")))
    return False


_brain_sync._do_post = _blocked_brain_post

try:
    from app import dictation as _dictation  # noqa: E402

    if hasattr(_dictation, "_post_to_brain_note"):
        _dictation._post_to_brain_note = lambda *a, **k: False
except Exception:  # dictation importa hardware (pynput/sounddevice); best-effort
    pass


# ---------------------------------------------------------------------------
# Audio real: importar web.api ya no dispara la recuperacion de arranque, pero
# aun asi ningun test debe poder ver (ni consumir) los WAV inflight / de
# cuarentena reales de recordings/ si quedaron huerfanos tras un crash.
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _isolate_recordings_dirs(tmp_path, monkeypatch):
    import config
    from app import recorder

    monkeypatch.setattr(recorder, "INFLIGHT_DIR", tmp_path / "rec_inflight")
    monkeypatch.setattr(config, "RECORDINGS_DIR", tmp_path / "recordings")
    yield
