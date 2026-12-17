"""Reunion 123 ("Anderson Partners", 2026-09-04): la transcripcion final via
Groq cloud STT fallo con 413 Payload Too Large y `_process_meeting_recording`
igual borro el unico WAV de ~5h42m en su `finally`. Encima `_finish_recording`
nunca habia guardado `source_file` en la DB, asi que ni siquiera hubo un
registro de donde estaba el audio - se recupero a mano grepeando
flow_runtime.log y encontrando los .wav huerfanos en %TEMP%.

Estos tests cubren las dos correcciones:
- `_finish_recording` persiste `source_file` apenas se corta la grabacion,
  antes de que el procesamiento en background pueda fallar o el proceso
  pueda morirse.
- `_process_meeting_recording` solo borra el audio si la transcripcion salio
  bien; si falla, lo manda a `recordings/failed/` (cuarentena) en vez de
  perderlo, y actualiza `source_file` a la nueva ubicacion.
"""

import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import config


@pytest.fixture
def client(monkeypatch, tmp_path):
    """App con DB y carpeta de recordings temporales; nunca toca las reales."""
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(config, "_cache", {**config._DEFAULTS, "brain_webhook_url": ""})
    monkeypatch.setattr(config, "RECORDINGS_DIR", tmp_path / "recordings")

    from fastapi.testclient import TestClient
    import web.api as api
    from db.models import init_db, Meeting

    api.Session = init_db(str(config.DB_PATH))

    # Las minutas/titulos no son el objeto de este test: se mockean para que
    # no salgan a pegarle a Ollama/una API en la nube real.
    monkeypatch.setattr(api.llm_service, "generate_title", lambda text: "Titulo generado")
    monkeypatch.setattr(api.llm_service, "generate_summary",
                        lambda text, **kw: "## Minuta\n- listo")
    monkeypatch.setattr(api, "sync_meeting_to_brain_bg", lambda mid: None)

    return TestClient(api.app, raise_server_exceptions=False), api, Meeting


def _make_audio_file(tmp_path, name="meeting.wav") -> str:
    p = tmp_path / name
    p.write_bytes(b"RIFF....WAVEfmt ")  # contenido no importa, no se parsea
    return str(p)


# ---------------------------------------------------------------------------
# _finish_recording: source_file debe quedar en la DB, no solo en memoria
# ---------------------------------------------------------------------------
def test_finish_recording_persiste_source_file(client, tmp_path):
    c, api, Meeting = client
    session = api.Session()
    session.add(Meeting(title="Grabando...", source="PC", status="recording"))
    session.commit()
    meeting_id = session.query(Meeting).first().id
    session.close()

    audio_path = _make_audio_file(tmp_path)
    result = {
        "duration": 20520.0,  # ~5h42m, como la reunion 123
        "channels": "both",
        "stop_reason": "manual",
        "path": audio_path,
        "channel_errors": None,
        "mic_seconds": 20520.0,
        "system_seconds": 20520.0,
    }
    api._finish_recording(meeting_id, result)

    session = api.Session()
    m = session.query(Meeting).get(meeting_id)
    session.close()
    assert m.status == "processing"
    assert m.source_file == audio_path, (
        "sin esto, un crash entre _finish_recording y que termine el "
        "procesamiento deja el audio imposible de encontrar desde la DB"
    )


def test_finish_recording_no_falla_si_la_reunion_ya_no_existe(client):
    c, api, Meeting = client
    # meeting_id inexistente: no debe tirar excepcion.
    api._finish_recording(999, {"duration": 1.0, "channels": "mic",
                                "stop_reason": "manual", "path": "no-existe.wav",
                                "channel_errors": None, "mic_seconds": 1.0,
                                "system_seconds": 0.0})


# ---------------------------------------------------------------------------
# _process_meeting_recording: borrar SOLO si la transcripcion salio bien
# ---------------------------------------------------------------------------
def test_transcripcion_exitosa_borra_el_audio(client, tmp_path, monkeypatch):
    c, api, Meeting = client
    session = api.Session()
    session.add(Meeting(title="Grabando...", source="PC", status="processing"))
    session.commit()
    meeting_id = session.query(Meeting).first().id
    session.close()

    audio_path = _make_audio_file(tmp_path)
    monkeypatch.setattr(api.whisper_service, "transcribe_audio",
                        lambda path: ("hola mundo", 12.3))

    api._process_meeting_recording(meeting_id, audio_path)

    assert not pathlib.Path(audio_path).exists(), (
        "una transcripcion exitosa ya dejo el texto a salvo en la DB - "
        "el audio debe borrarse"
    )
    session = api.Session()
    m = session.query(Meeting).get(meeting_id)
    session.close()
    assert m.status == "completed"
    assert m.transcript == "hola mundo"


def test_transcripcion_fallida_pone_el_audio_en_cuarentena_no_lo_borra(client, tmp_path, monkeypatch):
    """Este es el bug de la reunion 123: un 413 Payload Too Large (o
    cualquier otra falla de transcripcion) no debe destruir la unica copia
    del audio."""
    c, api, Meeting = client
    session = api.Session()
    session.add(Meeting(title="Grabando...", source="PC", status="processing"))
    session.commit()
    meeting_id = session.query(Meeting).first().id
    session.close()

    audio_path = _make_audio_file(tmp_path)

    def _boom(path):
        raise RuntimeError("413 Payload Too Large")

    monkeypatch.setattr(api.whisper_service, "transcribe_audio", _boom)

    api._process_meeting_recording(meeting_id, audio_path)

    assert not pathlib.Path(audio_path).exists(), "se tuvo que MOVER, no quedar en su lugar"

    quarantine_dir = config.RECORDINGS_DIR / "failed"
    quarantined = list(quarantine_dir.glob(f"meeting_{meeting_id}_*"))
    assert len(quarantined) == 1, "el audio tiene que sobrevivir en cuarentena"

    session = api.Session()
    m = session.query(Meeting).get(meeting_id)
    session.close()
    assert m.status == "error"
    assert m.source_file == str(quarantined[0]), (
        "sin esto, el audio se recupera pero nadie en la DB sabe donde quedo"
    )


def test_transcripcion_fallida_sin_reunion_no_rompe(client, tmp_path):
    """meeting_id no existe en la DB (p.ej. se borro mientras procesaba, el
    caso mas temprano posible: ni siquiera se llega a transcribir). La
    cuarentena no debe explotar por no encontrar la fila a actualizar, y el
    audio se conserva igual - no hay forma de saber si la falta de fila es
    permanente."""
    c, api, Meeting = client
    audio_path = _make_audio_file(tmp_path)

    api._process_meeting_recording(999999, audio_path)

    assert not pathlib.Path(audio_path).exists()
    quarantine_dir = config.RECORDINGS_DIR / "failed"
    assert list(quarantine_dir.glob("meeting_999999_*")), "igual se conserva el audio"
