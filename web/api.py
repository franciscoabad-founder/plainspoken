"""
Plainspoken - FastAPI web application.
"""

import sys
import os
import re
import shutil
import time
import asyncio
import threading
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import FastAPI, HTTPException, UploadFile, File, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field, ConfigDict
from sqlalchemy import and_, case, func
import config
from db.models import init_db, Meeting, Dictation, Note, Vocabulary
from app import (
    whisper_service, llm_service, recorder, vocabulary, live_transcript,
    desktop_window, home_stats,
)
from app.brain_sync import sync_meeting_to_brain_bg
from app.stt import STT_REGISTRY, local_whisper
from app.llm import LLM_REGISTRY

WEB_DIR = Path(__file__).parent
Session = init_db(str(config.DB_PATH))

_active_meeting_id: int | None = None

# Reuniones que un worker esta procesando AHORA en este proceso. Una fila en
# status "processing" que no este aca es un huerfano (reinicio/crash a mitad).
_processing_ids: set[int] = set()
_processing_lock = threading.Lock()

# Nombre de plantilla: mismo allowlist que PUT /api/prompts/{name}.
_TEMPLATE_NAME_RE = r"^[A-Za-z0-9_-]*$"
_AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".ogg", ".opus", ".aac", ".amr", ".flac",
               ".webm", ".mp4"}
_PLACEHOLDER_TITLES = ("grabando", "procesando", "recuperando")


def _claim_processing(meeting_id: int) -> bool:
    """Marca la reunion como 'en proceso'. False si ya la tiene un worker."""
    with _processing_lock:
        if meeting_id in _processing_ids:
            return False
        _processing_ids.add(meeting_id)
        return True


def _release_processing(meeting_id: int) -> None:
    with _processing_lock:
        _processing_ids.discard(meeting_id)


def _run_claimed(meeting_id: int, audio_path: str) -> None:
    """Corre el procesamiento y suelta el claim pase lo que pase."""
    try:
        _process_meeting_recording(meeting_id, audio_path)
    finally:
        _release_processing(meeting_id)


def _submit_processing(meeting_id: int, audio_path: str):
    """Encola _process_meeting_recording en el executor marcando la reunion como
    'en proceso' (para que el retry no la confunda con un huerfano)."""
    _claim_processing(meeting_id)
    return asyncio.get_event_loop().run_in_executor(
        None, _run_claimed, meeting_id, audio_path
    )


def _find_meeting_audio(m) -> str | None:
    """Busca el audio de una reunion: source_file, recordings/, y la cuarentena
    recordings/failed/ (donde _quarantine_audio lo deja como meeting_<id>_*)."""
    candidates: list[Path] = []
    if m.source_file:
        src = Path(m.source_file)
        candidates.append(src)
        candidates.append(config.RECORDINGS_DIR / src.name)
        candidates.append(config.RECORDINGS_DIR / "failed" / f"meeting_{m.id}_{src.name}")
    for c in candidates:
        try:
            if c.is_file():
                return str(c)
        except OSError:
            continue
    failed_dir = config.RECORDINGS_DIR / "failed"
    try:
        hits = [p for p in failed_dir.glob(f"meeting_{m.id}_*")
                if p.suffix.lower() in _AUDIO_EXTS and p.is_file()]
    except OSError:
        hits = []
    if hits:
        return str(max(hits, key=lambda p: p.stat().st_mtime))
    return None


def _cleanup_stuck_recordings():
    """On startup, any meeting still in 'recording' is an orphan from a crash
    or shutdown. The recorder now flushes audio to disk every second, so try
    to salvage the inflight WAVs before declaring the audio lost.

    Devuelve los reprocesos pendientes como [(meeting_id, audio_path)]; el
    caller decide cuando lanzar el procesamiento."""
    recovered = None
    try:
        recovered = recorder.recover_inflight()
    except Exception as e:
        print(f"[Web] Error recuperando audio inflight: {e}")

    session = Session()
    try:
        stuck = session.query(Meeting).filter(Meeting.status == "recording").all()
        salvage_id = None
        for m in stuck:
            if recovered and salvage_id is None:
                # Only one recording can exist at a time, so the inflight audio
                # belongs to the (single) orphaned meeting.
                salvage_id = m.id
                m.status = "processing"
                m.stop_reason = "crash_recovered"
                m.title = "Recuperando grabacion interrumpida..."
                m.duration_seconds = recovered["duration"]
                m.channels = recovered["channels"]
                m.source_file = recovered["path"]
                print(f"[Web] Meeting {m.id} interrumpida - audio recuperado de disco "
                      f"({round(recovered['duration'])}s), reprocesando")
            else:
                m.status = "error"
                m.stop_reason = "crash"
                m.title = "Error: grabacion interrumpida (cierre/apagado), audio perdido"
                print(f"[Web] Meeting {m.id} estaba atascada en 'recording' - marcada como error")
        if recovered and salvage_id is None:
            # Inflight audio without an orphaned meeting row (crash in the tiny
            # window between recorder.start() and the DB insert).
            m = Meeting(title="Recuperando grabacion interrumpida...", source="PC",
                        status="processing", channels=recovered["channels"],
                        stop_reason="crash_recovered",
                        duration_seconds=recovered["duration"],
                        source_file=recovered["path"])
            session.add(m)
            session.flush()
            salvage_id = m.id
            print(f"[Web] Audio inflight sin reunion asociada - creada meeting {m.id}")
        if stuck or salvage_id:
            session.commit()
    finally:
        session.close()

    if recovered and salvage_id:
        return [(salvage_id, recovered["path"])]
    return []


def _recover_stuck_processing(skip_ids=()) -> list[tuple[int, str]]:
    """Al arrancar, toda reunion en 'processing' que ningun worker tiene es un
    huerfano (Plainspoken se reinicio mientras transcribia). Si su audio sigue en disco
    se devuelve para re-encolar; si no, queda en 'error' con un mensaje claro.
    Los audios del celular los reprocesa el watcher (reusa la misma fila)."""
    requeue: list[tuple[int, str]] = []
    session = Session()
    try:
        rows = session.query(Meeting).filter(Meeting.status == "processing").all()
        changed = False
        for m in rows:
            if m.id in skip_ids or m.id in _processing_ids:
                continue
            if m.source == "Celular":
                if m.source_file and os.path.exists(m.source_file):
                    continue  # el watcher lo retoma (misma fila) en su scan
                audio = None
            else:
                audio = _find_meeting_audio(m)
            if audio:
                if m.source_file != audio:
                    m.source_file = audio
                    changed = True
                requeue.append((m.id, audio))
                print(f"[Web] Meeting {m.id} atascada en 'processing' - audio "
                      f"encontrado ({audio}), re-encolando")
                continue
            m.status = "error"
            if not m.stop_reason:
                m.stop_reason = "crash"
            current = (m.title or "").strip().lower()
            if not current or current.startswith(_PLACEHOLDER_TITLES):
                m.title = "Error: Plainspoken se reinicio mientras procesaba y el audio ya no existe"
            changed = True
            print(f"[Web] Meeting {m.id} atascada en 'processing' sin audio - marcada como error")
        if changed:
            session.commit()
    finally:
        session.close()
    return requeue


RECOVERY_START_DELAY = 90.0  # segundos; los tests lo ponen en 0
_startup_done = False
_startup_lock = threading.Lock()


def startup_recovery() -> None:
    """Recuperacion de reuniones huerfanas. Es EXPLICITA (la llaman run.py y el
    evento startup de FastAPI), nunca al importar el modulo: importar web.api
    desde pytest tras un crash consumia/borraba los WAV inflight reales.
    Idempotente: solo corre una vez por proceso."""
    global _startup_done
    with _startup_lock:
        if _startup_done:
            return
        _startup_done = True
    try:
        queue = list(_cleanup_stuck_recordings())
        queue += _recover_stuck_processing(skip_ids={mid for mid, _ in queue})
    except Exception as e:
        print(f"[Web] Error en la recuperacion de arranque: {e}")
        return
    if not queue:
        return

    for mid, _ in queue:
        _claim_processing(mid)

    def _worker(items=tuple(queue)):
        # El re-proceso (anti-eco, voces) usa mucha CPU: si arranca junto con
        # Plainspoken, el dictado tarda minutos en quedar listo (16-nov-2026: 2 min
        # 17 s en vez de ~15 s). Primero que arranque todo lo demas.
        time.sleep(RECOVERY_START_DELAY)
        for mid, path in items:  # de a una: transcribir es pesado
            try:
                _run_claimed(mid, path)
            except Exception as e:
                print(f"[Web] Re-proceso de meeting {mid} fallo: {e}")

    threading.Thread(target=_worker, daemon=True, name="meeting-recovery").start()


app = FastAPI(title="Plainspoken", docs_url="/docs")
class _NoHeuristicCacheStaticFiles(StaticFiles):
    """StaticFiles normal manda Last-Modified pero no Cache-Control. Sin ese
    header, los navegadores (Chrome/pywebview incluidos) aplican cache
    heuristica (RFC 7234): sirven el CSS/JS viejo del disco SIN pedirle nada
    al servidor, ni siquiera un If-None-Match. Cada vez que se actualiza el
    CSS o el JS de Plainspoken, la ventana de escritorio puede seguir
    mostrando la version vieja hasta que el usuario fuerce un hard-refresh
    (verificado 2026-09-08: la vista previa embebida servia colors.css con la
    paleta anterior pese a un restart completo de Plainspoken). `no-cache` fuerza
    revalidacion por ETag en cada carga: sigue siendo barato (304 si no
    cambio) pero garantiza contenido fresco en cuanto el archivo cambia."""
    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/static", _NoHeuristicCacheStaticFiles(directory=str(WEB_DIR / "static")), name="static")

from web.interview_api import router as _interview_router  # noqa: E402
app.include_router(_interview_router)


_STATE_CHANGING_METHODS = {"POST", "PUT", "DELETE", "PATCH"}


def _origin_allowed(origin: str) -> bool:
    port = config.get("web_port") or 5000
    allowed = {f"http://localhost:{port}", f"http://127.0.0.1:{port}",
               f"http://[::1]:{port}"}
    allowed.update(str(o).rstrip("/") for o in (config.get("web_allowed_origins") or []))
    return origin.rstrip("/") in allowed


@app.on_event("startup")
async def _on_startup():
    # Recuperacion de reuniones huerfanas (ver startup_recovery). No bloquea el
    # loop: toca DB y disco.
    await asyncio.to_thread(startup_recovery)


@app.middleware("http")
async def host_based_auth(request: Request, call_next):
    # Anti-CSRF: una pagina web cualquiera puede hacer que el navegador del
    # usuario mande POST/PUT/DELETE a localhost:5000. Esos requests llevan un
    # Origin ajeno; los de la propia app (pywebview, sendBeacon) llevan el de
    # localhost, y los clientes sin navegador (curl, urllib) no mandan Origin.
    if request.method in _STATE_CHANGING_METHODS:
        origin = request.headers.get("origin")
        if origin is not None and not _origin_allowed(origin):
            return JSONResponse(
                status_code=403,
                content={"detail": f"Forbidden: origen no permitido ({origin})"},
            )

    # Retrieve configured web host. If "0.0.0.0", all connections are allowed.
    web_host = config.get("web_host") or "127.0.0.1"
    if web_host == "0.0.0.0":
        return await call_next(request)

    # For local-only configurations, ensure requests originate from localhost
    # This prevents CSRF/DNS rebinding attacks by validating the request host.
    # Allow 127.0.0.1, localhost, and ::1, plus testserver
    allowed_hosts = {"127.0.0.1", "localhost", "[::1]", "::1", "testserver", "testclient"}
    host = request.client.host if request.client else None

    # Check origin/host headers as well to prevent DNS rebinding
    forwarded_host = request.headers.get("host", "").split(":")[0]

    # TestClient sets host="testclient"
    if host not in allowed_hosts:
        return JSONResponse(
            status_code=403,
            content={"detail": f"Forbidden: API is restricted to local network access (host: {host})"}
        )

    if forwarded_host and forwarded_host not in allowed_hosts:
        return JSONResponse(
            status_code=403,
            content={"detail": f"Forbidden: Invalid Host header (host: {forwarded_host})"}
        )

    return await call_next(request)


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------
class DictationIn(BaseModel):
    text: str = Field(..., max_length=500000)
    raw_text: str | None = Field(None, max_length=500000)
    was_pasted: bool = False
    app_target: str | None = Field(None, max_length=255)
    duration_seconds: float | None = Field(None, ge=0)
    word_count: int | None = Field(None, ge=0)

class DictationUpdate(BaseModel):
    text: str = Field(..., max_length=500000)

class MeetingUpdate(BaseModel):
    title: str | None = Field(None, max_length=255)
    summary: str | None = Field(None, max_length=500000)
    focus: str | None = Field(None, max_length=1000)
    live_notes: str | None = Field(None, max_length=500000)
    template: str | None = Field(None, max_length=100, pattern=_TEMPLATE_NAME_RE)

class MeetingNotes(BaseModel):
    live_notes: str = Field("", max_length=500000)

class RegenerateSummary(BaseModel):
    template: str | None = Field(None, max_length=100, pattern=_TEMPLATE_NAME_RE)

class RecordingStart(BaseModel):
    use_mic: bool = True
    use_system: bool = True
    mic_label: str | None = Field(None, max_length=100)
    system_label: str | None = Field(None, max_length=100)
    max_duration_seconds: float | None = Field(None, ge=0)
    # Device selection. None = system default. The mic is referenced by its
    # WASAPI name (indices shift between boots); the speaker by soundcard id.
    mic_device_name: str | None = Field(None, max_length=255)
    system_device_id: str | None = Field(None, max_length=255)
    focus: str | None = Field(None, max_length=1000)
    template: str | None = Field(None, max_length=100, pattern=_TEMPLATE_NAME_RE)

class NoteIn(BaseModel):
    title: str = Field("", max_length=255)
    content: str = Field("", max_length=500000)

class NoteUpdate(BaseModel):
    title: str | None = Field(None, max_length=255)
    content: str | None = Field(None, max_length=500000)

class SettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    whisper_model: str | None = Field(None, max_length=100)
    whisper_device: str | None = Field(None, max_length=50)
    whisper_compute_type: str | None = Field(None, max_length=50)
    ollama_model: str | None = Field(None, max_length=100)
    ollama_url: str | None = Field(None, max_length=1000)
    hotkey: str | None = Field(None, max_length=50)
    cleanup_enabled: bool | None = None
    cleanup_before_paste: bool | None = None
    voice_commands_enabled: bool | None = None
    watch_folder: str | None = Field(None, max_length=1000)
    language: str | None = Field(None, max_length=50)
    brain_webhook_url: str | None = Field(None, max_length=1000)
    hands_free_hotkey: str | None = Field(None, max_length=50)
    brain_note_hotkey: str | None = Field(None, max_length=50)
    private_hotkey: str | None = Field(None, max_length=50)
    # 0 means "sin limite" (the shared update_settings() filter drops real
    # None values, so 0 is used as the "clear the cap" sentinel on the wire).
    recording_max_duration_seconds: float | None = Field(None, ge=0)
    # 0 = nunca descargar el modelo por inactividad.
    whisper_idle_unload_minutes: float | None = Field(None, ge=0)
    stt_provider: str | None = Field(None, max_length=50)
    llm_provider: str | None = Field(None, max_length=50)
    dictation_llm_provider: str | None = Field(None, max_length=50)
    groq_api_key: str | None = Field(None, max_length=500)
    elevenlabs_api_key: str | None = Field(None, max_length=500)
    dictation_stt_provider: str | None = Field(None, max_length=50)
    openai_api_key: str | None = Field(None, max_length=500)
    anthropic_api_key: str | None = Field(None, max_length=500)
    openrouter_api_key: str | None = Field(None, max_length=500)
    groq_stt_model: str | None = Field(None, max_length=100)
    groq_llm_model: str | None = Field(None, max_length=100)
    openai_llm_model: str | None = Field(None, max_length=100)
    anthropic_llm_model: str | None = Field(None, max_length=100)
    openrouter_llm_model: str | None = Field(None, max_length=100)
    chatgpt_llm_model: str | None = Field(None, max_length=100)
    chatgpt_fallback_provider: str | None = Field(None, max_length=50)
    overlay_x: int | None = Field(None)
    overlay_y: int | None = Field(None)
    # Mic al que cae el dictado si el default de Windows falla. "" = automatico.
    dictation_backup_mic_name: str | None = Field(None, max_length=200)


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------
def _static_asset_version() -> int:
    """mtime entero del CSS de marca, usado como cache-buster en ?v=.

    Motivo: Cache-Control: no-cache en el mount de /static (ver
    _NoHeuristicCacheStaticFiles arriba) solo evita la cache heuristica de
    ahora en adelante. Un cliente que YA tenia el CSS viejo en su cache de
    disco (la ventana de escritorio de Plainspoken lleva meses abierta) sigue
    sirviendolo sin revalidar hasta que la URL cambia. Atar la version al
    mtime real, calculado en cada carga de la pagina, garantiza que cualquier
    cambio de CSS/JS se vea de inmediato sin depender de que alguien se
    acuerde de bumpear un numero a mano. Verificado en vivo el 2026-09-08: un
    reskin completo con Plainspoken reiniciado seguia mostrando la paleta vieja hasta
    aplicar esto."""
    try:
        return int((WEB_DIR / "static" / "css" / "plainspoken.css").stat().st_mtime)
    except OSError:
        return 0


def _inject_asset_version(html: str) -> str:
    v = _static_asset_version()
    html = html.replace('/static/css/plainspoken.css"', f'/static/css/plainspoken.css?v={v}"')
    html = html.replace('/static/js/app.js"', f'/static/js/app.js?v={v}"')
    html = html.replace('/static/js/format.js"', f'/static/js/format.js?v={v}"')
    return html


@app.get("/", response_class=HTMLResponse)
async def index():
    html_path = WEB_DIR / "templates" / "index.html"
    html_content = await asyncio.to_thread(html_path.read_text, encoding="utf-8")
    return HTMLResponse(_inject_asset_version(html_content))


@app.get("/start", response_class=HTMLResponse)
async def first_steps():
    page = await asyncio.to_thread((WEB_DIR / "templates" / "start.html").read_text, encoding="utf-8")
    return HTMLResponse(page, headers={"X-Frame-Options": "DENY", "Cache-Control": "no-store"})


_first_audio_lock = threading.Lock()


@app.post("/api/first-dictation")
async def first_dictation(request: Request, language: str = "es"):
    """Short local-only microphone test. No inbox, cloud provider or text logging."""
    import numpy as np
    if (request.url.hostname not in {"127.0.0.1", "localhost", "::1"}
            or request.headers.get("origin") != f"{request.url.scheme}://{request.url.netloc}"):
        raise HTTPException(403, "Local access only")
    if language not in {"es", "en"} or request.headers.get("content-type") != "audio/pcm":
        raise HTTPException(400, "Expected mono PCM at 16 kHz")
    audio = bytearray()
    async for chunk in request.stream():
        if len(audio) + len(chunk) > 16000 * 2 * 60:
            raise HTTPException(413, "Maximum 60 seconds")
        audio.extend(chunk)
    if len(audio) < 9600 or len(audio) % 2:
        raise HTTPException(400, "Invalid audio length")

    def decode():
        if not _first_audio_lock.acquire(blocking=False):
            raise HTTPException(409, "Busy")
        try:
            return local_whisper.transcribe_array(np.frombuffer(audio, dtype="<i2"), language=language, beam_size=5)
        except Exception as exc:
            raise HTTPException(503, "Local model unavailable") from exc
        finally:
            _first_audio_lock.release()

    return {"text": await asyncio.to_thread(decode)}


@app.get("/meeting-window", response_class=HTMLResponse)
async def meeting_window():
    """Ventana aparte para tomar notas durante una reunion (estilo Granola):
    editor de notas arriba, transcripcion en vivo abajo. Se abre con
    ?id=<meeting_id> desde la app principal."""
    html_path = WEB_DIR / "templates" / "meeting_window.html"
    html_content = await asyncio.to_thread(html_path.read_text, encoding="utf-8")
    return HTMLResponse(_inject_asset_version(html_content))


# ---------------------------------------------------------------------------
# Dictation Inbox API
# ---------------------------------------------------------------------------
@app.post("/api/dictation/inbox")
async def create_dictation(data: DictationIn):
    session = Session()
    try:
        word_count = data.word_count or len(data.text.split())
        d = Dictation(
            text=data.text,
            raw_text=data.raw_text,
            source="dictation",
            was_pasted=data.was_pasted,
            app_target=data.app_target,
            duration_seconds=data.duration_seconds,
            word_count=word_count,
        )
        session.add(d)
        session.commit()
        return {"id": d.id, "text": d.text, "created_at": str(d.created_at)}
    finally:
        session.close()


@app.get("/api/dictation/inbox")
async def list_dictations(q: str = "", limit: int = 50, offset: int = 0):
    session = Session()
    try:
        base = session.query(Dictation)
        if q:
            base = base.filter(Dictation.text.contains(q))
        total = base.count()
        items = base.order_by(Dictation.created_at.desc()).offset(offset).limit(limit).all()
        return {
            "total": total,
            "offset": offset,
            "limit": limit,
            "items": [
                {
                    "id": d.id,
                    "text": d.text,
                    "raw_text": d.raw_text,
                    "created_at": str(d.created_at),
                    "source": d.source,
                    "was_pasted": bool(d.was_pasted),
                    "app_target": d.app_target or "",
                    "duration_seconds": d.duration_seconds or 0,
                    "word_count": d.word_count or 0,
                }
                for d in items
            ],
        }
    finally:
        session.close()


@app.get("/api/dictation/stats")
async def dictation_stats():
    """Dashboard stats: total words, total minutes spoken, dictation count."""
    session = Session()
    try:
        from sqlalchemy import func
        result = session.query(
            func.count(Dictation.id),
            func.coalesce(func.sum(Dictation.word_count), 0),
            func.coalesce(func.sum(Dictation.duration_seconds), 0.0),
        ).first()
        total_count = result[0] or 0
        total_words = int(result[1])
        total_seconds = float(result[2])
        return {
            "total_dictations": total_count,
            "total_words": total_words,
            "total_minutes": round(total_seconds / 60, 1),
        }
    finally:
        session.close()


@app.put("/api/dictation/{did}")
async def update_dictation(did: int, data: DictationUpdate):
    session = Session()
    try:
        d = session.query(Dictation).get(did)
        if not d:
            raise HTTPException(404)
        original_text = d.text
        d.text = data.text
        d.word_count = len(data.text.split())
        session.commit()

        # Learn from edit if text actually changed
        if original_text != data.text:
            try:
                vocabulary.learn_from_edit(original_text, data.text, dictation_id=did)
            except Exception as e:
                print(f"[Vocab] Learning error: {e}")

        return {"ok": True}
    finally:
        session.close()


@app.delete("/api/dictation/{did}")
async def delete_dictation(did: int):
    session = Session()
    try:
        d = session.query(Dictation).get(did)
        if not d:
            raise HTTPException(404)
        session.delete(d)
        session.commit()
        return {"ok": True}
    finally:
        session.close()


@app.post("/api/dictation/{did}/to-note")
async def dictation_to_note(did: int):
    session = Session()
    try:
        d = session.query(Dictation).get(did)
        if not d:
            raise HTTPException(404)
        note = Note(title=d.text[:60], content=d.text)
        session.add(note)
        session.delete(d)
        session.commit()
        return {"note_id": note.id}
    finally:
        session.close()


# ---------------------------------------------------------------------------
# System health
# ---------------------------------------------------------------------------
@app.get("/api/system/health")
async def system_health():
    """Live status of every subsystem, for the Settings badge."""
    llm_health = await asyncio.get_event_loop().run_in_executor(None, llm_service.check_health)
    return {
        "llm": llm_health,
        "llm_provider": config.get("llm_provider") or "local",
        "whisper_ready": whisper_service.is_model_ready(),
        "whisper": whisper_service.get_state(),
        "dictation": _dictation_status(),
        "recording": recorder.is_recording(),
        "mic": recorder.get_mic_status(),
        "loopback": recorder.get_loopback_status(),
    }


# ---------------------------------------------------------------------------
# ChatGPT (Sign in with ChatGPT): usar el plan del usuario como proveedor LLM
# ---------------------------------------------------------------------------
@app.get("/api/llm/chatgpt/status")
async def chatgpt_status():
    from app.llm import chatgpt_auth
    from app.llm.chatgpt import usage_limited, USAGE_URL
    st = await asyncio.to_thread(chatgpt_auth.status)
    st["usage_limited"] = usage_limited()
    st["usage_url"] = USAGE_URL
    return st


@app.post("/api/llm/chatgpt/login")
async def chatgpt_login():
    """Abre el navegador del sistema y espera el callback en background (max
    5 min). El frontend hace polling a /status hasta logged_in."""
    from app.llm import chatgpt_auth
    return chatgpt_auth.start_login()


@app.post("/api/llm/chatgpt/logout")
async def chatgpt_logout():
    from app.llm import chatgpt_auth
    return await asyncio.to_thread(chatgpt_auth.logout)


@app.get("/api/llm/chatgpt/models")
async def chatgpt_models():
    """[{slug, display_name}] de /v1/models (visibility == "list"). [] sin login."""
    from app.llm import get_llm_provider
    provider = get_llm_provider("chatgpt")
    return {"models": await asyncio.to_thread(provider.list_model_choices)}


def _dictation_status() -> dict:
    """Estado del dictado. El modulo corre en el mismo proceso que la web app
    (run.py lanza ambos), pero si Plainspoken se arranco solo como servidor web el
    import puede no tener listener: se reporta como no disponible."""
    try:
        from app import dictation
        return dictation.dictation_status()
    except Exception as e:
        return {"available": False, "error": str(e)}


@app.get("/api/dictation/status")
async def dictation_status():
    return _dictation_status()


@app.post("/api/dictation/reset")
async def dictation_reset():
    """Reinicia el listener de teclado y recarga Whisper sin cerrar Plainspoken.

    Es el equivalente a cerrar desde el tray y volver a abrir, que era la
    unica salida cuando el hotkey dejaba de responder.
    """
    try:
        from app import dictation
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Dictado no disponible: {e}")

    status = await asyncio.to_thread(dictation.reset_dictation)
    # listener_alive por si solo no alcanza: sigue en True aunque Windows haya
    # soltado el hook por su cuenta, que es justo el caso que este boton
    # existe para arreglar. listener_verified es la inyeccion de F24 que
    # confirma que el hook de verdad responde.
    ok = bool(status.get("listener_verified")) and status.get("listener_error") is None
    return {"ok": ok, "status": status}


# ---------------------------------------------------------------------------
# Meetings API - Fixed routes MUST come before {mid} parametric routes
# ---------------------------------------------------------------------------
@app.get("/api/meetings/recording-status")
async def recording_status():
    last_sound = recorder.last_sound_time()
    silence_secs = (time.time() - last_sound) if last_sound > 0 and recorder.is_recording() else 0
    return {
        "is_recording": recorder.is_recording(),
        "active_meeting_id": _active_meeting_id if recorder.is_recording() else None,
        "elapsed": recorder.elapsed(),
        "has_loopback": recorder.has_loopback(),
        "silence_seconds": round(silence_secs),
        "captured": recorder.captured_seconds(),
        "last_error": recorder.get_last_error(),
        "channels": recorder.channel_status(),
        "stop_reason": recorder.get_stop_reason(),
        "paused": recorder.is_paused(),
        "paused_seconds": round(recorder.paused_seconds()),
    }


@app.post("/api/meetings/pause")
async def pause_meeting_recording():
    """Pausa la grabacion en curso (break). El audio de la pausa no se graba
    ni se transcribe; el cronometro se congela."""
    if not recorder.is_recording():
        raise HTTPException(409, "No hay una grabacion en curso")
    recorder.pause()
    return {"paused": recorder.is_paused(), "elapsed": recorder.elapsed()}


@app.post("/api/meetings/resume")
async def resume_meeting_recording():
    if not recorder.is_recording():
        raise HTTPException(409, "No hay una grabacion en curso")
    recorder.resume()
    return {"paused": recorder.is_paused(), "elapsed": recorder.elapsed()}


@app.post("/api/app/show")
def show_main_window():
    # def (no async): corre en el threadpool, asi un hilo de UI ocupado no
    # congela el event loop de FastAPI.
    """Trae al frente la ventana principal. La usa run.py cuando se abre una
    segunda copia (click en el icono de la barra de tareas con la app oculta
    en el tray): en vez de morir en silencio, le pide a esta que se muestre."""
    try:
        import webview
        if webview.windows:
            w = webview.windows[0]
            w.show()
            try:
                w.restore()
            except Exception:
                pass
            return {"shown": True}
    except Exception as e:
        print(f"[Web] No se pudo mostrar la ventana principal: {e}")
    return {"shown": False}


@app.get("/api/meetings/templates")
async def summary_templates():
    """Plantillas de minuta disponibles (prompts/minuta*.txt)."""
    return {"templates": config.list_summary_templates()}


@app.get("/api/meetings/recording-options")
async def recording_options():
    mic = recorder.get_mic_status()
    loopback = recorder.get_loopback_status()
    devices = recorder.list_devices()
    return {
        "mic_available": mic["available"],
        "mic_device": mic.get("device"),
        "loopback_available": loopback["available"],
        "loopback_device": loopback.get("device"),
        "mics": devices["mics"],
        "speakers": devices["speakers"],
        "last_mic_device": config.get("recording_last_mic_device") or None,
        "last_system_device": config.get("recording_last_system_device") or None,
        "default_mic_label": config.get("recording_last_mic_label"),
        "default_system_label": config.get("recording_last_system_label"),
        "default_max_duration_seconds": config.get("recording_max_duration_seconds") or None,
    }


@app.post("/api/meetings/start-recording")
async def start_meeting_recording(data: RecordingStart = RecordingStart()):
    global _active_meeting_id
    if recorder.is_recording():
        raise HTTPException(400, "Ya hay una grabacion en curso")
    if not data.use_mic and not data.use_system:
        raise HTTPException(400, "Hay que activar al menos un canal (microfono o sistema)")

    mic_label = (data.mic_label or config.get("recording_last_mic_label") or "Yo").strip() or "Yo"
    system_label = (data.system_label or config.get("recording_last_system_label") or "them").strip() or "them"
    # None on the wire means "sin limite para esta grabacion" - no fallback to
    # the configured default here, the frontend already prefills that value.
    max_duration = data.max_duration_seconds

    mic_index = recorder.resolve_mic_index(data.mic_device_name) if data.use_mic else None
    ok, err = recorder.start(
        data.use_mic, data.use_system, max_duration,
        mic_device_index=mic_index,
        system_device_id=data.system_device_id,
    )
    if not ok:
        raise HTTPException(400, err or "No se pudo iniciar la grabacion")

    channels = "both" if (data.use_mic and data.use_system) else ("mic" if data.use_mic else "system")

    session = Session()
    try:
        m = Meeting(
            title="Grabando...", source="PC", status="recording",
            channels=channels, mic_label=mic_label, system_label=system_label,
            focus=data.focus, template=data.template,
        )
        session.add(m)
        session.commit()
        meeting_id = m.id
        _active_meeting_id = meeting_id
    finally:
        session.close()

    # Remember these as the defaults to prefill next time's modal with.
    config.update({
        "recording_last_mic_label": mic_label,
        "recording_last_system_label": system_label,
        "recording_last_mic_device": data.mic_device_name or "",
        "recording_last_system_device": data.system_device_id or "",
        "recording_max_duration_seconds": max_duration or 0,
    })

    ch_status = recorder.channel_status()
    print(f"[Web] Grabacion iniciada - meeting {meeting_id}, canales={channels}, "
          f"mic={ch_status['mic'].get('device') or '-'}, "
          f"sistema={data.system_device_id or 'default'}, "
          f"max={max_duration or 'sin limite'}s")

    loop = asyncio.get_event_loop()
    def _on_stop(reason: str):
        print(f"[Web] Auto-stop ({reason}) - meeting {meeting_id}")
        asyncio.run_coroutine_threadsafe(_auto_stop_meeting(meeting_id, reason), loop)
    recorder.set_stop_callback(_on_stop)

    # Transcripcion en vivo para la ventana de notas. Si falla arrancar, la
    # grabacion sigue igual: lo unico que se pierde es el panel en vivo.
    try:
        live_transcript.start(
            meeting_id, mic_label=mic_label, system_label=system_label,
            on_update=_persist_live_transcript,
        )
    except Exception as e:
        print(f"[Web] No se pudo iniciar la transcripcion en vivo: {e}")

    return {
        "meeting_id": meeting_id, "status": "recording",
        "channels": channels, "mic_label": mic_label, "system_label": system_label,
    }


def _persist_live_transcript(meeting_id: int, text: str):
    """Guarda la transcripcion en vivo en la fila de la reunion. Corre en el
    thread del worker de live_transcript, por eso abre su propia sesion."""
    session = Session()
    try:
        m = session.query(Meeting).get(meeting_id)
        if m:
            m.live_transcript = text
            session.commit()
    except Exception as e:
        print(f"[Web] No se pudo persistir la transcripcion en vivo: {e}")
    finally:
        session.close()


def _mark_meeting_error(meeting_id: int, detail: str, stop_reason: str | None = None):
    """A recording died without producing audio - never leave the row stuck
    in 'recording', mark it as error with the reason visible in the title."""
    session = Session()
    try:
        m = session.query(Meeting).get(meeting_id)
        if m and m.status == "recording":
            m.status = "error"
            m.title = f"Error: {detail}"
            m.stop_reason = stop_reason
            session.commit()
            print(f"[Web] Meeting {meeting_id} marcada como error: {detail}")
    finally:
        session.close()


def _finish_recording(meeting_id: int, result: dict):
    """Persist a stopped recording's outcome and queue transcription.

    Persisting `source_file` here (not just passing it in-memory to the
    background executor call below) matters: if Plainspoken crashes or restarts
    between this function returning and `_process_meeting_recording`
    finishing, the meeting is stuck in "processing" - without the path saved
    to the DB there is no way to find the audio again short of grepping logs
    and guessing among leftover temp files (as happened with meeting 123,
    a ~5h42m recording stranded as orphaned temp .wav files in %TEMP%).
    """
    session = Session()
    try:
        m = session.query(Meeting).get(meeting_id)
        if m:
            m.status = "processing"
            m.duration_seconds = result["duration"]
            m.channels = result["channels"]
            m.stop_reason = result["stop_reason"]
            m.source_file = result["path"]
            session.commit()
    finally:
        session.close()
    if result["channel_errors"]:
        print(f"[Web] Meeting {meeting_id}: termino con errores de canal: "
              f"{result['channel_errors']}")
    print(f"[Web] Meeting {meeting_id} detenida ({result['stop_reason']}): "
          f"canales={result['channels']}, mic={result['mic_seconds']}s, "
          f"sistema={result['system_seconds']}s, {round(result['duration'])}s totales")


def _stop_recorder_and_live(reason: str) -> dict | None:
    """Corta la transcripcion en vivo y luego el recorder, en ese orden: el
    worker de live hace un flush final del audio que quedo sin transcribir, y
    recorder.stop() resetea los canales (y con ellos el tap)."""
    try:
        live_transcript.stop(timeout=15)
    except Exception as e:
        print(f"[Web] Error deteniendo la transcripcion en vivo: {e}")
    return recorder.stop(reason=reason)


async def _auto_stop_meeting(meeting_id: int, reason: str = ""):
    global _active_meeting_id
    if _active_meeting_id != meeting_id:
        # Callback tardio: un stop manual ya cerro esta grabacion (o incluso
        # ya empezo otra). No tocar el recorder - detendriamos la reunion
        # equivocada y le atribuiriamos su audio a esta.
        print(f"[Web] Auto-stop ({reason}) ignorado: meeting {meeting_id} ya no es la activa")
        return
    # El mix de una reunion larga tarda: fuera del event loop.
    result = await asyncio.get_event_loop().run_in_executor(
        None, lambda: _stop_recorder_and_live(reason or "auto")
    )
    _active_meeting_id = None
    if not result:
        detail = recorder.get_last_error() or "sin audio capturado"
        if reason == "audio_error":
            detail = f"todos los canales de audio murieron ({recorder.get_last_error() or 'desconocido'})"
        elif reason == "silence":
            detail = "detenida por silencio, sin audio capturado"
        _mark_meeting_error(meeting_id, detail, stop_reason=reason or None)
        return
    _finish_recording(meeting_id, result)
    _submit_processing(meeting_id, result["path"])


@app.post("/api/meetings/upload")
async def upload_meeting(file: UploadFile = File(...)):
    import tempfile
    tmp = tempfile.NamedTemporaryFile(
        suffix=Path(file.filename).suffix or ".wav",
        delete=False,
    )
    try:
        # Por chunks, no `await file.read()` entero: una grabacion de celular
        # de 185 MB entraba completa a RAM antes de tocar el disco.
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            tmp.write(chunk)
    finally:
        tmp.close()
    session = Session()
    try:
        m = Meeting(title="Procesando...", source="Upload", status="processing",
                    source_file=tmp.name)
        session.add(m)
        session.commit()
        meeting_id = m.id
    finally:
        session.close()
    _submit_processing(meeting_id, tmp.name)
    return {"meeting_id": meeting_id, "status": "processing"}


# Parametric routes
@app.get("/api/meetings")
async def list_meetings():
    session = Session()
    try:
        # Solo las columnas que se muestran: antes se cargaban las filas
        # completas (transcript/summary/live_transcript de horas) cada 5 s.
        has_summary = case(
            (and_(Meeting.summary.isnot(None), Meeting.summary != ""), True),
            else_=False,
        )
        has_notes = case(
            (func.length(func.trim(Meeting.live_notes, " " + chr(9) + chr(13) + chr(10))) > 0, True),
            else_=False,
        )
        rows = session.query(
            Meeting.id, Meeting.title, Meeting.created_at, Meeting.duration_seconds,
            Meeting.source, Meeting.status, Meeting.synced_to_brain,
            Meeting.stop_reason, has_summary.label("has_summary"),
            # live_notes puede ser largo: solo se necesita saber si hay algo.
            has_notes.label("has_notes"),
        ).order_by(Meeting.created_at.desc()).all()
        return [
            {
                "id": r.id,
                "title": r.title,
                "created_at": str(r.created_at),
                "duration_seconds": r.duration_seconds,
                "source": r.source,
                "status": r.status,
                "has_summary": bool(r.has_summary),
                "has_notes": bool(r.has_notes),
                "synced_to_brain": bool(r.synced_to_brain),
                "stop_reason": r.stop_reason,
            }
            for r in rows
        ]
    finally:
        session.close()


@app.get("/api/meetings/{mid}")
async def get_meeting(mid: int):
    session = Session()
    try:
        m = session.query(Meeting).get(mid)
        if not m:
            raise HTTPException(404)
        return {
            "id": m.id,
            "title": m.title,
            "transcript": m.transcript,
            "summary": m.summary,
            "created_at": str(m.created_at),
            "duration_seconds": m.duration_seconds,
            "source": m.source,
            "status": m.status,
            "synced_to_brain": bool(m.synced_to_brain),
            "stop_reason": m.stop_reason,
            "channels": m.channels,
            "focus": m.focus,
            "live_notes": m.live_notes,
            "live_transcript": m.live_transcript,
            "template": m.template,
            "mic_label": m.mic_label,
            "system_label": m.system_label,
            # Audio guardado en cuarentena tras un fallo: se puede reintentar.
            "can_retry_transcription": bool(
                m.status != "processing" and m.source_file
                and "failed" in Path(m.source_file).parts
                and os.path.exists(m.source_file)
            ),
        }
    finally:
        session.close()


@app.get("/api/meetings/{mid}/live")
async def meeting_live(mid: int):
    """Estado en vivo de una reunion: notas guardadas + segmentos de la
    transcripcion en curso. Si la reunion ya no es la activa, devuelve lo que
    quedo persistido para que la ventana de notas siga sirviendo tras el stop."""
    session = Session()
    try:
        m = session.query(Meeting).get(mid)
        if not m:
            raise HTTPException(404)
        is_active = recorder.is_recording() and _active_meeting_id == mid
        segments = live_transcript.get_segments(mid) if is_active else []
        return {
            "id": m.id,
            "title": m.title,
            "status": m.status,
            "created_at": str(m.created_at),
            "is_recording": is_active,
            "paused": bool(is_active and recorder.is_paused()),
            "elapsed": recorder.elapsed() if is_active else (m.duration_seconds or 0),
            "live_notes": m.live_notes or "",
            "segments": segments,
            "live_transcript": m.live_transcript or "",
            "transcript": m.transcript,
            "summary": m.summary,
            "focus": m.focus,
            "template": m.template,
            "captured": recorder.captured_seconds() if is_active else None,
            "channels_health": recorder.channel_status() if is_active else None,
        }
    finally:
        session.close()


@app.post("/api/meetings/{mid}/open-window")
async def open_meeting_notes_window(mid: int):
    """Abre la ventana de notas como ventana nativa de la app de escritorio.

    Devuelve {"opened": false} cuando no hay GUI pywebview en este proceso
    (Plainspoken headless, o abierto desde el navegador o desde el celular via
    Tailscale). En ese caso el frontend cae solo a window.open."""
    session = Session()
    try:
        if not session.query(Meeting).get(mid):
            raise HTTPException(404)
    finally:
        session.close()

    opened = await asyncio.to_thread(
        desktop_window.open_meeting_window, mid, config.get("web_port")
    )
    return {"opened": opened, "mode": "desktop" if opened else "browser"}


@app.put("/api/meetings/{mid}/notes")
async def update_meeting_notes(mid: int, data: MeetingNotes):
    """Autosave de las notas que el usuario escribe durante la reunion."""
    session = Session()
    try:
        m = session.query(Meeting).get(mid)
        if not m:
            raise HTTPException(404)
        m.live_notes = data.live_notes
        session.commit()
        return {"ok": True}
    finally:
        session.close()


@app.post("/api/meetings/{mid}/notes-beacon")
async def notes_beacon(mid: int, data: MeetingUpdate):
    """Ultimo guardado al cerrar la ventana de notas. navigator.sendBeacon solo
    hace POST, por eso este gemelo del PUT: sin el, cerrar la ventana justo
    despues de escribir pierde ese ultimo parrafo."""
    session = Session()
    try:
        m = session.query(Meeting).get(mid)
        if not m:
            raise HTTPException(404)
        if data.live_notes is not None:
            m.live_notes = data.live_notes
        if data.title is not None:
            m.title = data.title
        session.commit()
        return {"ok": True}
    finally:
        session.close()


@app.put("/api/meetings/{mid}")
async def update_meeting(mid: int, data: MeetingUpdate):
    session = Session()
    try:
        m = session.query(Meeting).get(mid)
        if not m:
            raise HTTPException(404)
        if data.title is not None:
            m.title = data.title
        if data.summary is not None:
            m.summary = data.summary
        if data.focus is not None:
            m.focus = data.focus
        if data.live_notes is not None:
            m.live_notes = data.live_notes
        if data.template is not None:
            m.template = data.template
        session.commit()
        return {"ok": True}
    finally:
        session.close()


@app.delete("/api/meetings/{mid}")
async def delete_meeting(mid: int):
    session = Session()
    try:
        m = session.query(Meeting).get(mid)
        if not m:
            raise HTTPException(404)
        session.delete(m)
        session.commit()
        return {"ok": True}
    finally:
        session.close()


@app.post("/api/meetings/{mid}/regenerate-summary")
async def regenerate_summary(mid: int, data: RegenerateSummary = RegenerateSummary()):
    session = Session()
    try:
        m = session.query(Meeting).get(mid)
        if not m:
            raise HTTPException(404)
        # Si la transcripcion final fallo pero hubo transcripcion en vivo, esa
        # alcanza para una minuta: mejor eso que negarse.
        source = m.transcript or m.live_transcript
        if not source:
            raise HTTPException(400, "No transcript")
        if data.template is not None:
            m.template = data.template
        try:
            summary = await llm_service.generate_summary_async(
                source, focus=m.focus, notes=m.live_notes, template_name=m.template,
            )
        except Exception as e:
            # Sin este catch la excepcion sale como un 500 crudo de Starlette,
            # cuyo body el navegador nunca termina de leer: el `await
            # res.json()` del frontend queda colgado para siempre y el boton
            # "Regenerar" se muere en "Generando...". Un error JSON explicito
            # cierra el ciclo y ademas dice que fue Ollama.
            print(f"[Web] Fallo generando la minuta de la reunion {mid}: {e}")
            raise HTTPException(
                503, f"No se pudo generar la minuta (Ollama no respondio): {e}"
            )
        m.summary = summary
        m.synced_to_brain = False
        session.commit()
        # Re-sync the updated summary to the brain
        sync_meeting_to_brain_bg(mid)
        return {"summary": summary}
    finally:
        session.close()


@app.post("/api/meetings/{mid}/retry-transcription")
async def retry_meeting_transcription(mid: int):
    """Reintenta la transcripcion de una reunion cuyo audio quedo en
    cuarentena (recordings/failed/) tras un fallo de red o de Groq, o de una
    reunion atascada en 'processing' que ningun worker esta procesando."""
    session = Session()
    try:
        m = session.query(Meeting).get(mid)
        if not m:
            raise HTTPException(404, "Reunion no encontrada")
        stuck = m.status == "processing"
        if stuck and mid in _processing_ids:
            raise HTTPException(409, "La reunion ya se esta procesando")
        if stuck and m.source == "Celular":
            raise HTTPException(
                400, "Los audios del celular los reprocesa el watcher de OneDrive")
        # Atascada: se busca el audio donde sea. Si no, solo audio en cuarentena:
        # al terminar bien _process_meeting_recording borra el archivo, y el
        # source_file del watcher apunta al original del celular en OneDrive.
        path = (_find_meeting_audio(m) if stuck else m.source_file) or ""
        if (not path or not os.path.exists(path)
                or (not stuck and "failed" not in Path(path).parts)):
            raise HTTPException(400, "No hay audio guardado para reintentar esta reunion")
        if not _claim_processing(mid):
            raise HTTPException(409, "La reunion ya se esta procesando")
        m.status = "processing"
        m.source_file = path
        try:
            session.commit()
        except Exception:
            _release_processing(mid)
            raise
    finally:
        session.close()

    # _submit_processing vuelve a reclamar el mismo id: es idempotente (el id ya
    # esta en el set), el claim lo suelta _run_claimed al terminar.
    _submit_processing(mid, path)
    return {"status": "processing"}


@app.post("/api/meetings/stop-recording/{mid}")
async def stop_meeting_recording(mid: int):
    global _active_meeting_id
    if _active_meeting_id is not None and mid != _active_meeting_id:
        # Stale/duplicate request (retry, leftover tab). Don't stop the
        # recorder or touch meeting `mid` - it isn't the one actually
        # recording, so doing so would misattribute the active audio or
        # double-process it.
        raise HTTPException(409, f"Meeting {mid} is not the active recording ({_active_meeting_id})")
    result = await asyncio.get_event_loop().run_in_executor(
        None, lambda: _stop_recorder_and_live("manual")
    )
    _active_meeting_id = None
    if not result:
        _mark_meeting_error(mid, recorder.get_last_error() or "sin audio capturado",
                            stop_reason="manual")
        raise HTTPException(400, "No habia audio capturado - la reunion se marco como error")

    _finish_recording(mid, result)

    # Process in background
    _submit_processing(mid, result["path"])

    return {"status": "processing", "duration": result["duration"],
            "channel_errors": result["channel_errors"]}


def _quarantine_audio(meeting_id: int, audio_path: str) -> None:
    """Move a recording whose transcription failed into recordings/failed/
    instead of losing it. Used when transcription raises - a 413 Payload Too
    Large from Groq, a network error, etc - all of which are retriable if the
    audio survives. Also persists the new location to source_file so the
    meeting can be resumed later from the DB alone, with no log-grepping."""
    try:
        quarantine_dir = config.RECORDINGS_DIR / "failed"
        quarantine_dir.mkdir(parents=True, exist_ok=True)
        if Path(audio_path).resolve().parent == quarantine_dir.resolve():
            # Ya estaba en cuarentena (fallo un reintento): se queda donde esta.
            dest = Path(audio_path)
        else:
            dest = quarantine_dir / f"meeting_{meeting_id}_{Path(audio_path).name}"
            shutil.move(audio_path, dest)
    except OSError as e:
        print(f"[Web] No se pudo poner en cuarentena el audio de la reunion "
              f"{meeting_id} ({audio_path}): {e}")
        return

    session = Session()
    try:
        m = session.query(Meeting).get(meeting_id)
        if m:
            m.source_file = str(dest)
            session.commit()
    finally:
        session.close()
    print(f"[Web] Meeting {meeting_id}: audio movido a cuarentena ({dest}) "
          f"tras fallo de transcripcion - se puede reintentar mas tarde")


def _read_title_summary(meeting_id: int) -> tuple[str | None, str | None]:
    """Titulo y minuta ACTUALES en la DB (sesion propia, sin cache de ORM)."""
    session = Session()
    try:
        row = session.query(Meeting.title, Meeting.summary).filter(
            Meeting.id == meeting_id).first()
        return (row[0], row[1]) if row else (None, None)
    finally:
        session.close()


def _process_meeting_recording(meeting_id: int, audio_path: str):
    session = Session()
    transcribed_ok = False
    try:
        m = session.query(Meeting).get(meeting_id)
        if not m:
            return

        try:
            if m.channels == "both":
                text, duration = whisper_service.transcribe_stereo_with_speakers(
                    audio_path,
                    mic_label=m.mic_label or "Yo",
                    system_label=m.system_label or "Participante",
                )
            elif m.channels in ("mic", "system"):
                label = m.mic_label if m.channels == "mic" else m.system_label
                raw_text, duration = whisper_service.transcribe_audio(audio_path)
                text = f"[{label}] {raw_text}" if raw_text.strip() and label else raw_text
            else:
                text, duration = whisper_service.transcribe_audio(audio_path)
            # La transcripcion es lo unico irrecuperable si se pierde el audio:
            # a partir de aca cualquier falla (titulo, minuta, sync al brain)
            # deja igual el audio libre para borrar, porque el texto ya esta a
            # salvo en la DB.
            transcribed_ok = True
        except Exception as e:
            # La pasada final fallo (red, Groq caido a mitad de un chunk). Si
            # el en vivo capturo la reunion, la reunion NO queda en "error":
            # se usa ese texto para minuta y brain, y el audio va igual a
            # cuarentena para poder reintentar la transcripcion completa
            # (reuniones 191 y 192, 14-oct-2026: tenian 43k y 96k chars en
            # vivo y quedaron en error sin minuta).
            if not (m.live_transcript or "").strip():
                raise
            print(f"[Web] Meeting {meeting_id}: fallo la transcripcion final ({e}); "
                  f"se usa la transcripcion en vivo y el audio queda para reintentar")
            text = ""
            duration = m.duration_seconds or 0.0

        # Si la pasada final salio vacia (audio muy bajo, VAD agresivo) pero la
        # transcripcion en vivo si capturo algo, no se tira ese texto.
        if not text.strip() and (m.live_transcript or "").strip():
            print(f"[Web] Meeting {meeting_id}: transcripcion final vacia, "
                  f"se usa la transcripcion en vivo como fallback")
            text = m.live_transcript

        m.transcript = text
        m.duration_seconds = duration

        # Solo autogenerar titulo si sigue el placeholder: si el usuario ya le
        # puso nombre en la ventana de notas, el LLM no se lo pisa.
        def _is_placeholder(title) -> bool:
            current = (title or "").strip().lower()
            return not current or current.startswith(_PLACEHOLDER_TITLES)

        original_summary = m.summary
        new_summary = None
        new_title = None

        if text.strip():
            try:
                new_summary = llm_service.generate_summary(
                    text, focus=m.focus, notes=m.live_notes, template_name=m.template,
                )
            except Exception as e:
                # No se traga en silencio: la minuta puede fallar (413, red,
                # rate limit) y hay que verlo en el log para reintentar con
                # "Regenerar". El transcript ya esta a salvo, la reunion queda
                # completed igual.
                print(f"[Web] Meeting {meeting_id}: fallo la minuta ({e}); "
                      f"transcript guardado, se puede regenerar")
            # El titulo sale DESPUES de la minuta y a partir de ella: con los
            # primeros 500 chars del transcript salian titulos de la charla
            # de arranque ("Frente frio baja temperatura en Tampico").
            if _is_placeholder(m.title):
                try:
                    new_title = llm_service.generate_title(
                        text, summary=new_summary or m.summary, focus=m.focus,
                        notes=m.live_notes,
                    )
                except Exception:
                    new_title = f"Reunion {m.created_at}"

            # Procesar tarda minutos (horas en reuniones largas): el usuario pudo
            # renombrar o editar la minuta mientras tanto. Se vuelve a leer la
            # fila JUSTO antes de escribir y solo se pisa lo que sigue sin tocar.
            fresh_title, fresh_summary = _read_title_summary(meeting_id)
            if new_summary is not None and (fresh_summary or None) == (original_summary or None):
                m.summary = new_summary
            if new_title is not None and _is_placeholder(fresh_title):
                m.title = new_title

        m.status = "completed"
        session.commit()

        # Sync to brain in a separate thread so processing never blocks on the webhook
        sync_meeting_to_brain_bg(m.id)
    except Exception as e:
        print(f"[Web] Meeting processing error: {e}")
        try:
            m.status = "error"
            session.commit()
        except Exception:
            pass
    finally:
        session.close()
        if transcribed_ok:
            # El texto ya esta guardado en la DB - el audio ya cumplio su
            # unico proposito y es seguro borrarlo.
            try:
                os.unlink(audio_path)
            except OSError:
                pass
        else:
            # La transcripcion fallo (413 Payload Too Large de Groq, error de
            # red, etc): borrar aca perderia la unica copia del audio para
            # siempre por una falla que capaz es reintentable. Cuarentena en
            # vez de unlink.
            _quarantine_audio(meeting_id, audio_path)


# ---------------------------------------------------------------------------
# Notes API
# ---------------------------------------------------------------------------
@app.get("/api/notes")
async def list_notes():
    session = Session()
    try:
        notes = session.query(Note).order_by(Note.updated_at.desc()).all()
        return [
            {
                "id": n.id,
                "title": n.title,
                "content": n.content,
                "created_at": str(n.created_at),
                "updated_at": str(n.updated_at),
            }
            for n in notes
        ]
    finally:
        session.close()


@app.post("/api/notes")
async def create_note(data: NoteIn):
    session = Session()
    try:
        n = Note(title=data.title, content=data.content)
        session.add(n)
        session.commit()
        return {"id": n.id}
    finally:
        session.close()


@app.get("/api/notes/{nid}")
async def get_note(nid: int):
    session = Session()
    try:
        n = session.query(Note).get(nid)
        if not n:
            raise HTTPException(404)
        return {
            "id": n.id,
            "title": n.title,
            "content": n.content,
            "created_at": str(n.created_at),
            "updated_at": str(n.updated_at),
        }
    finally:
        session.close()


@app.put("/api/notes/{nid}")
async def update_note(nid: int, data: NoteUpdate):
    session = Session()
    try:
        n = session.query(Note).get(nid)
        if not n:
            raise HTTPException(404)
        if data.title is not None:
            n.title = data.title
        if data.content is not None:
            n.content = data.content
        n.updated_at = datetime.now(timezone.utc)
        session.commit()
        return {"ok": True}
    finally:
        session.close()


@app.delete("/api/notes/{nid}")
async def delete_note(nid: int):
    session = Session()
    try:
        n = session.query(Note).get(nid)
        if not n:
            raise HTTPException(404)
        session.delete(n)
        session.commit()
        return {"ok": True}
    finally:
        session.close()


@app.get("/api/home")
async def get_home():
    """Stats de la semana + racha + feed unificado de actividad reciente,
    para la pantalla Home."""
    session = Session()
    try:
        try:
            stats = {
                "words_dictated_week": home_stats.words_dictated_this_week(session),
                "meeting_minutes_week": home_stats.meeting_minutes_this_week(session),
                "day_streak": home_stats.day_streak(session),
            }
            activity = [
                {**item, "timestamp": str(item["timestamp"])}
                for item in home_stats.recent_activity(session)
            ]
        except Exception as e:
            print(f"[Web] Fallo calculando stats del Home: {e}")
            raise HTTPException(503, "No se pudieron cargar los datos del Home")
    finally:
        session.close()
    return {"stats": stats, "activity": activity}


# ---------------------------------------------------------------------------
# Settings API
# ---------------------------------------------------------------------------
def _list_input_device_names() -> list[str]:
    """Nombres de los microfonos de entrada (misma enumeracion que
    GET /api/meetings/recording-options)."""
    mics = recorder.list_devices().get("mics", [])
    names = []
    for m in mics:
        name = m.get("name") if isinstance(m, dict) else str(m)
        if name and name not in names:
            names.append(name)
    return names


@app.get("/api/settings")
async def get_settings():
    settings = config.get_all()
    # Las API keys y las URLs de webhook nunca se mandan de vuelta en plano al
    # frontend (aunque sea localhost) - solo si estan seteadas. Las API keys
    # son obvias; las URLs de webhook porque el sufijo aleatorio de un webhook
    # de n8n ES su autenticacion, asi que leerla de la API equivale a filtrar
    # una credencial. Ninguno de estos campos lo lee el frontend de vuelta.
    for key_field in ("groq_api_key", "elevenlabs_api_key", "openai_api_key", "anthropic_api_key",
                      "openrouter_api_key", "brain_webhook_url", "brain_note_webhook_url"):
        settings[f"{key_field}_set"] = bool(settings.pop(key_field, ""))
    settings["watch_folder_resolved"] = config.resolve_watch_folder()
    settings["ollama_models"] = await llm_service.list_models_async()
    stt_provider = config.get("stt_provider") or "local"
    if stt_provider == "local":
        settings["whisper_models"] = [
            "tiny", "base", "small", "medium",
            "large-v2", "large-v3", "large-v3-turbo",
        ]
    else:
        # Los proveedores en la nube (Groq) no exponen un listado de
        # modelos de STT util - una sola opcion curada, igual que hacen
        # los proveedores de LLM en la nube en app/llm/cloud.py.
        settings["whisper_models"] = ["whisper-large-v3-turbo"]
    settings["stt_providers"] = list(STT_REGISTRY.keys())
    settings["llm_providers"] = list(LLM_REGISTRY.keys())
    try:
        settings["input_devices"] = _list_input_device_names()
    except Exception as e:
        print(f"[Web] No se pudo enumerar microfonos: {e}")
        settings["input_devices"] = []
    return settings


@app.put("/api/settings")
async def update_settings(data: SettingsUpdate) -> dict:
    updates = {k: v for k, v in data.model_dump().items() if v is not None}
    if updates:
        config.update(updates)
        # Reload whisper if model or provider changed. reload_model() solo lo
        # suelta: sin el ensure_model_async() el modelo quedaba descargado y
        # el guard del push-to-talk descartaba cada pulsacion hasta reiniciar
        # Plainspoken. Cambiar a un proveedor cloud tambien debe soltar el modelo
        # local para liberar VRAM si ya estaba cargado.
        if "whisper_model" in updates or "whisper_device" in updates or "stt_provider" in updates:
            whisper_service.reload_model()
            whisper_service.ensure_model_async()
    return {"ok": True}


# ---------------------------------------------------------------------------
# Prompts API
# ---------------------------------------------------------------------------
def _read_prompts_sync():
    prompts = {}
    for f in config.PROMPTS_DIR.iterdir():
        if f.suffix == ".txt":
            prompts[f.stem] = f.read_text(encoding="utf-8")
    return prompts

@app.get("/api/prompts")
async def get_prompts():
    return await asyncio.to_thread(_read_prompts_sync)


@app.put("/api/prompts/{name}")
async def update_prompt(name: str, data: dict):
    # `name` viene de la URL: sin validar, un `name` como "../../algo" escribe
    # un .txt fuera de prompts/ (path traversal -> escritura arbitraria de
    # archivos). Solo se permiten nombres de plantilla simples.
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise HTTPException(400, "Nombre de plantilla invalido")
    path = (config.PROMPTS_DIR / f"{name}.txt").resolve()
    if path.parent != config.PROMPTS_DIR.resolve():
        raise HTTPException(400, "Ruta de plantilla no permitida")
    content = data.get("content", "")
    await asyncio.to_thread(path.write_text, content, encoding="utf-8")
    return {"ok": True}


# ---------------------------------------------------------------------------
# Vocabulary API
# ---------------------------------------------------------------------------
class VocabIn(BaseModel):
    wrong_text: str = Field(..., max_length=255)
    correct_text: str = Field(..., max_length=255)
    protected: bool = False


class VocabUpdate(BaseModel):
    wrong_text: str | None = Field(None, max_length=255)
    correct_text: str | None = Field(None, max_length=255)
    protected: bool | None = None


@app.get("/api/vocabulary")
async def list_vocabulary():
    session = Session()
    try:
        items = session.query(Vocabulary).order_by(
            Vocabulary.times_applied.desc(), Vocabulary.created_at.desc()
        ).all()
        return [
            {
                "id": v.id,
                "wrong_text": v.wrong_text,
                "correct_text": v.correct_text,
                "source": v.source,
                "protected": v.protected,
                "times_applied": v.times_applied,
                "created_at": str(v.created_at),
                "last_used_at": str(v.last_used_at) if v.last_used_at else None,
            }
            for v in items
        ]
    finally:
        session.close()


@app.post("/api/vocabulary")
async def create_vocab(data: VocabIn):
    session = Session()
    try:
        v = Vocabulary(
            wrong_text=data.wrong_text,
            correct_text=data.correct_text,
            source="manual",
            protected=data.protected,
        )
        session.add(v)
        session.commit(); vocabulary.invalidate_cache()
        return {"id": v.id}
    finally:
        session.close()


@app.put("/api/vocabulary/{vid}")
async def update_vocab(vid: int, data: VocabUpdate):
    session = Session()
    try:
        v = session.query(Vocabulary).get(vid)
        if not v:
            raise HTTPException(404)
        if data.wrong_text is not None:
            v.wrong_text = data.wrong_text
        if data.correct_text is not None:
            v.correct_text = data.correct_text
        if data.protected is not None:
            v.protected = data.protected
        session.commit(); vocabulary.invalidate_cache()
        return {"ok": True}
    finally:
        session.close()


@app.delete("/api/vocabulary/{vid}")
async def delete_vocab(vid: int):
    session = Session()
    try:
        v = session.query(Vocabulary).get(vid)
        if not v:
            raise HTTPException(404)
        session.delete(v)
        session.commit(); vocabulary.invalidate_cache()
        return {"ok": True}
    finally:
        session.close()
