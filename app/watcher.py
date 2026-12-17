"""
Plainspoken - Folder watcher for phone recordings (OneDrive-aware).
Monitors a folder for new audio files and auto-processes them.
Handles OneDrive sync: waits for stable file size before processing.
Renames processed files to .processed.ext.
"""

import sys
import os
import time
import threading
import concurrent.futures

# Register NVIDIA DLL dirs before any transitive import of ctranslate2.
if sys.platform == "win32":
    import site
    from pathlib import Path as _Path
    _dll_dirs = []
    for _sp in site.getsitepackages():
        _nvidia_root = _Path(_sp) / "nvidia"
        if _nvidia_root.is_dir():
            for _pkg in _nvidia_root.iterdir():
                _bin = _pkg / "bin"
                if _bin.is_dir():
                    try:
                        os.add_dll_directory(str(_bin))
                    except Exception:
                        pass
                    _dll_dirs.append(str(_bin))
    if _dll_dirs:
        os.environ["PATH"] = os.pathsep.join(_dll_dirs) + os.pathsep + os.environ.get("PATH", "")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler
from pathlib import Path

import config
from db.models import init_db, Meeting, ProcessedFile
from app import whisper_service, llm_service
from app.brain_sync import sync_meeting_to_brain_bg

AUDIO_EXTENSIONS = {
    ".m4a", ".mp3", ".wav", ".ogg", ".opus", ".aac", ".amr", ".flac",
    ".webm", ".mp4",
}
# Files to ignore (OneDrive temp files, already processed)
IGNORE_PATTERNS = {".tmp", ".crdownload", ".partial"}
# Tras este numero de intentos fallidos el archivo se da por perdido (se renombra
# a .failed.ext) y deja de reencolarse en cada arranque.
MAX_ATTEMPTS = 3

Session = None

# watchdog/OneDrive is known to fire more than one filesystem event for a
# single write (on_created on the temp name, on_moved to the final name, or
# duplicate on_created events from the underlying ReadDirectoryChangesW
# call). Each event spawns its own thread, and is_processed() is a DB read
# that only becomes True *after* transcription + LLM calls finish - so two
# events for the same file landing close together both see "not processed"
# and both transcribe/summarize/POST-to-brain the same recording. Guard on
# the resolved path so only one thread processes a given file at a time.
_processing_lock = threading.Lock()
_processing_paths: set[str] = set()

_executor = concurrent.futures.ThreadPoolExecutor(max_workers=4)


def _submit_process(file_path: str):
    """_executor.submit() discards the returned Future by default, which
    silently swallows any exception raised before process_audio_file's own
    try/except takes over (its main body is already guarded, but the code
    that runs before that guard - _is_ignored, the _processing_paths check -
    is not). Attach a done-callback so a failure at least gets printed
    instead of vanishing, matching what a bare threading.Thread used to do."""
    future = _executor.submit(process_audio_file, file_path)

    def _log_if_failed(f):
        exc = f.exception()
        if exc is not None:
            print(f"[Watcher] Unhandled error processing {file_path}: {exc}")

    future.add_done_callback(_log_if_failed)


def _get_session():
    global Session
    if Session is None:
        Session = init_db(str(config.DB_PATH))
    return Session()


def _is_ignored(path: Path) -> bool:
    """Check if file should be ignored (temp, partial, already processed)."""
    name = path.name.lower()
    # OneDrive temp files
    if name.startswith("~") or name.startswith("."):
        return True
    # Already processed
    if ".processed." in name or ".failed." in name:
        return True
    # Temp/partial extensions
    if path.suffix.lower() in IGNORE_PATTERNS:
        return True
    return False


def _is_audio(path: Path) -> bool:
    return path.suffix.lower() in AUDIO_EXTENSIONS


def _file_identity(path: Path) -> tuple[int | None, float | None]:
    """(tamano, mtime) del archivo, o (None, None) si no se puede leer."""
    try:
        st = path.stat()
        return st.st_size, st.st_mtime
    except OSError:
        return None, None


def _same_file(row_size, row_mtime, identity) -> bool:
    """True si el archivo en disco es el mismo que se registro. Las filas viejas
    (sin tamano/mtime) cuentan como 'el mismo' para no reprocesar el historico."""
    if identity is None or row_size is None:
        return True
    size, mtime = identity
    if size is None:
        return True
    if size != row_size:
        return False
    if row_mtime is not None and mtime is not None and abs(mtime - row_mtime) > 2:
        return False
    return True


def _row_is_final(row, identity) -> bool:
    """La fila cierra el archivo (procesado, o fallo definitivo) Y sigue siendo
    el mismo archivo. Un archivo nuevo que reusa un nombre viejo no cuenta."""
    if row is None:
        return False
    final = bool(row.done) or (row.attempts or 0) >= MAX_ATTEMPTS
    return final and _same_file(row.file_size, row.file_mtime, identity)


def is_processed(file_path: str, identity=None) -> bool:
    session = _get_session()
    try:
        row = session.query(ProcessedFile).filter_by(file_path=file_path).first()
        return _row_is_final(row, identity)
    finally:
        session.close()


def _mark_processed(file_path: str, meeting_id: int | None = None, identity=None):
    size, mtime = identity if identity else (None, None)
    session = _get_session()
    try:
        row = session.query(ProcessedFile).filter_by(file_path=file_path).first()
        if row is None:
            row = ProcessedFile(file_path=file_path)
            session.add(row)
        row.meeting_id = meeting_id
        row.file_size = size
        row.file_mtime = mtime
        row.done = True
        row.attempts = 0
        session.commit()
    finally:
        session.close()


def _record_failed_attempt(file_path: str, meeting_id: int | None, identity=None) -> int:
    """Suma un intento fallido para este archivo y devuelve el total. Si el
    archivo cambio (otro archivo con el mismo nombre) la cuenta arranca de cero."""
    size, mtime = identity if identity else (None, None)
    session = _get_session()
    try:
        row = session.query(ProcessedFile).filter_by(file_path=file_path).first()
        if row is None:
            row = ProcessedFile(file_path=file_path, attempts=0, done=False)
            session.add(row)
        elif not _same_file(row.file_size, row.file_mtime, identity) or row.done:
            row.attempts = 0
        row.done = False
        row.meeting_id = meeting_id
        row.file_size = size
        row.file_mtime = mtime
        row.attempts = (row.attempts or 0) + 1
        session.commit()
        return row.attempts
    finally:
        session.close()


def _wait_for_stable_file(path: Path, stable_seconds: int = 3, timeout: int = 120) -> bool:
    """Wait until file size is stable for `stable_seconds`.
    Returns True if file is stable, False if timed out or disappeared.

    El timeout crece con el tamano del archivo: una grabacion de celular de
    150+ MB sincronizando por OneDrive con conexion lenta no termina de bajar
    en 2 minutos, y con el timeout fijo se descartaba en silencio hasta el
    proximo arranque de Plainspoken."""
    start = time.time()
    prev_size = -1
    stable_count = 0

    try:
        size_mb = path.stat().st_size / (1024 * 1024)
        # 30s extra por cada 10 MB ya presentes, hasta 30 min
        timeout = int(min(max(timeout, size_mb * 3), 1800))
    except OSError:
        pass

    while time.time() - start < timeout:
        try:
            if not path.exists():
                return False
            curr_size = path.stat().st_size
            if curr_size == 0:
                time.sleep(1)
                continue
            if curr_size == prev_size:
                stable_count += 1
                if stable_count >= stable_seconds:
                    return True
            else:
                stable_count = 0
            prev_size = curr_size
        except OSError:
            pass
        time.sleep(1)

    return False


def _rename_processed(path: Path) -> Path | None:
    """Rename file to name.processed.ext. Returns new path or None on error."""
    new_name = f"{path.stem}.processed{path.suffix}"
    new_path = path.parent / new_name
    try:
        path.rename(new_path)
        print(f"[Watcher] Renamed: {path.name} -> {new_name}")
        return new_path
    except OSError as e:
        print(f"[Watcher] Could not rename {path.name}: {e}")
        return None


def _rename_failed(path: Path) -> Path | None:
    """Rename file to name.failed.ext (el watcher lo ignora). None si falla."""
    new_path = path.parent / f"{path.stem}.failed{path.suffix}"
    try:
        path.rename(new_path)
        print(f"[Watcher] Renamed (fallo definitivo): {path.name} -> {new_path.name}")
        return new_path
    except OSError as e:
        print(f"[Watcher] Could not rename {path.name} to .failed: {e}")
        return None


def _label_from_filename(path: Path) -> str:
    """'Pedro Ruiz cliente 1.mp3' -> 'Pedro Ruiz cliente 1'. Vacio
    si el nombre es generico de la grabadora (Recording_2026..., 20261016_...)."""
    import re
    stem = path.stem
    if stem.lower().endswith(".processed"):
        stem = stem[: -len(".processed")]
    label = re.sub(r"[_]+", " ", stem).strip()
    generic = re.fullmatch(
        r"(?i)(standard recording|new recording|voice recording|voice memo|nueva grabaci[oó]n|grabaci[oó]n de voz|recording|grabaci[oó]n|audio|voice|nota de voz|record|rec)?"
        r"[\s\-]*[\d\s\-\.:]*", label)
    # Nombres automaticos de WhatsApp / grabadoras: PTT-20260507-WA0054,
    # AUD-20260507-WA0012, "WhatsApp Audio 2026-05-07 at 10.15.32".
    whatsapp = re.fullmatch(r"(?i)(ptt|aud|whatsapp audio|whatsapp ptt)[\s\-]*[\w\s\-\.:]*", label)
    if whatsapp and re.search(r"\d{6,}|\d{4}-\d{2}-\d{2}", label):
        return ""
    return "" if generic else label


def _recorded_at(path: Path):
    """datetime (UTC naive, como el resto de la DB) de cuando se grabo el
    audio: el mtime del archivo, que OneDrive preserva del celular. None si
    no se puede leer o es absurdo (futuro)."""
    from datetime import datetime, timezone
    try:
        ts = path.stat().st_mtime
    except OSError:
        return None
    if ts > time.time() + 60:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).replace(tzinfo=None)


def _compose_title(file_label: str, topic: str) -> str:
    topic = (topic or "").strip()
    if not file_label:
        return topic
    if not topic or topic.lower() in file_label.lower():
        return file_label
    return f"{file_label} - {topic}"


def process_audio_file(file_path: str):
    """Process a single audio file: wait for stable, transcribe, summarize, rename."""
    path = Path(file_path)
    print(f"[Watcher] Detected: {path.name}")

    if _is_ignored(path):
        print(f"[Watcher] Ignoring: {path.name}")
        return

    lock_key = str(path.resolve()) if path.exists() else str(path)
    with _processing_lock:
        if lock_key in _processing_paths:
            print(f"[Watcher] Already being processed by another thread: {path.name}")
            return
        _processing_paths.add(lock_key)

    try:
        _process_audio_file_locked(file_path, path)
    finally:
        with _processing_lock:
            _processing_paths.discard(lock_key)


def _process_audio_file_locked(file_path: str, path: Path):
    if is_processed(file_path, _file_identity(path)):
        print(f"[Watcher] Already processed: {path.name}")
        return

    # Wait for OneDrive to finish syncing
    print(f"[Watcher] Waiting for stable file size: {path.name}")
    if not _wait_for_stable_file(path):
        # No es un no-op: el archivo queda SIN procesar y sin entrada en el
        # inbox. Se recupera en el proximo arranque (scan_and_process_existing),
        # pero hay que poder verlo en el log en vez de que desaparezca.
        print(f"[Watcher] AVISO: {path.name} no termino de sincronizar a tiempo. "
              f"Queda sin procesar hasta el proximo arranque de Plainspoken")
        return

    identity = _file_identity(path)
    session = _get_session()
    meeting = None
    try:
        # Reusar la fila de un intento anterior del MISMO archivo: antes cada
        # reinicio agregaba otra fila "Procesando..." por cada archivo fallido.
        meeting = (
            session.query(Meeting)
            .filter(Meeting.source == "Celular",
                    Meeting.source_file == file_path,
                    Meeting.status.in_(("processing", "error")))
            .order_by(Meeting.id.desc())
            .first()
        )
        if meeting is not None:
            meeting.status = "processing"
            print(f"[Watcher] Reusando la reunion {meeting.id} para {path.name}")
        else:
            meeting = Meeting(
                title="Procesando...",
                source="Celular",
                source_file=file_path,
                status="processing",
            )
            # Fecha = cuando se grabo (mtime del archivo), no cuando se proceso:
            # tres audios del celular procesados juntos quedaban con la misma hora
            # y el brain los fechaba mal (auditoria 17-oct-2026).
            recorded_at = _recorded_at(path)
            if recorded_at is not None:
                meeting.created_at = recorded_at
            session.add(meeting)
        session.commit()

        # Transcribe
        text, duration = whisper_service.transcribe_audio(file_path)
        meeting.transcript = text
        meeting.duration_seconds = duration

        if not text.strip():
            meeting.title = "(Sin contenido detectado)"
            meeting.status = "completed"
            session.commit()
            _mark_processed(file_path, meeting.id, identity)
            _rename_processed(path)
            return

        # El nombre del archivo es lo que el usuario escribio a proposito
        # ("Pedro Ruiz cliente 1"): dice con quien fue y de que cliente.
        # Antes se tiraba y quedaba solo el titulo del LLM, que salia de la
        # charla de arranque y no tenia el nombre de nadie: los agentes del
        # brain no encontraban la reunion buscando por persona o cliente.
        file_label = _label_from_filename(path)

        # Generate summary
        # Si esto falla, la reunion queda 'completed' pero SIN minuta, y
        # brain_sync se salta toda reunion sin minuta: nunca llegaria al brain.
        # Por eso el fallo se loguea fuerte (es reintentable con "Regenerar"),
        # igual que en web/api.py::_process_meeting_recording.
        try:
            summary = llm_service.generate_summary(text, focus=file_label or None)
            meeting.summary = summary
        except Exception as e:
            print(f"[Watcher] Meeting {meeting.id}: fallo la minuta ({e}); "
                  f"transcript guardado, se puede regenerar. NO se sincroniza "
                  f"al brain hasta tener minuta")

        # Titulo = nombre del archivo + tema real (sacado de la minuta).
        try:
            topic = llm_service.generate_title(text, summary=meeting.summary,
                                               focus=file_label or None)
        except Exception as e:
            print(f"[Watcher] Title generation failed: {e}")
            topic = ""
        meeting.title = _compose_title(file_label, topic) or path.stem

        meeting.status = "completed"
        session.commit()

        # Sync to brain in a separate thread so processing never blocks on the webhook
        sync_meeting_to_brain_bg(meeting.id)

        # Mark as processed in DB and rename file
        _mark_processed(file_path, meeting.id, identity)
        _rename_processed(path)

        print(f"[Watcher] Done: {meeting.title}")

    except Exception as e:
        print(f"[Watcher] Error processing {path.name}: {e}")
        try:
            session.rollback()
        except Exception:
            pass
        meeting_id = getattr(meeting, "id", None) if meeting is not None else None
        try:
            attempts = _record_failed_attempt(file_path, meeting_id, identity)
        except Exception as rec_err:
            print(f"[Watcher] No se pudo registrar el intento fallido: {rec_err}")
            attempts = 0
        gave_up = attempts >= MAX_ATTEMPTS
        if meeting is not None:
            try:
                meeting.status = "error"
                if gave_up and (meeting.title or "").strip().lower().startswith("procesando"):
                    meeting.title = f"Error: no se pudo transcribir tras {attempts} intentos ({path.name})"
                session.commit()
            except Exception as commit_err:
                print(f"[Watcher] Could not mark meeting as error: {commit_err}")
        if gave_up:
            print(f"[Watcher] {path.name}: {attempts} intentos fallidos, se deja de reintentar")
            new_path = _rename_failed(path)
            if new_path is not None and meeting is not None:
                try:
                    meeting.source_file = str(new_path)
                    session.commit()
                except Exception:
                    pass
        # Debajo del tope NO se renombra: queda para reintentar en el proximo arranque.
    finally:
        session.close()


class AudioHandler(FileSystemEventHandler):
    def on_created(self, event):
        if event.is_directory:
            return
        path = Path(event.src_path)
        if _is_audio(path) and not _is_ignored(path):
            _submit_process(event.src_path)

    def on_moved(self, event):
        """Handle OneDrive renames (temp -> final name)."""
        if event.is_directory:
            return
        path = Path(event.dest_path)
        if _is_audio(path) and not _is_ignored(path):
            _submit_process(event.dest_path)


def scan_and_process_existing(folder: str | None = None):
    """On startup, process any audio files that haven't been processed yet.
    Files already in ProcessedFile table are skipped."""
    watch_path = Path(folder or config.resolve_watch_folder())
    if not watch_path.exists():
        return

    pending = []
    session = _get_session()
    try:
        # Optimization: Fetch all rows in one query
        rows = {r.file_path: r for r in session.query(ProcessedFile).all()}

        for f in watch_path.iterdir():
            if not _is_audio(f) or _is_ignored(f):
                continue
            if not _row_is_final(rows.get(str(f)), _file_identity(f)):
                pending.append(str(f))
    finally:
        session.close()

    if pending:
        print(f"[Watcher] Found {len(pending)} unprocessed files - queuing...")
        for fp in pending:
            _submit_process(fp)
    else:
        print("[Watcher] No unprocessed files found at startup")


def start_watcher(folder: str | None = None):
    """Start watching a folder for new audio files."""
    watch_path = folder or config.resolve_watch_folder()
    Path(watch_path).mkdir(parents=True, exist_ok=True)

    # Process any files that arrived while the app was offline
    scan_and_process_existing(watch_path)

    print(f"[Watcher] Monitoring: {watch_path}")

    observer = Observer()
    observer.schedule(AudioHandler(), watch_path, recursive=False)
    observer.start()
    return observer


if __name__ == "__main__":
    observer = start_watcher()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        observer.stop()
    observer.join()
