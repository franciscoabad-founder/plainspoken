"""
Plainspoken - Brain sync: sends completed meeting data to the personal brain webhook.
"""

import sys
import os
import time
import threading
import re
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config

# Three independent triggers (immediately-after-processing, startup retry,
# periodic retry) can all see the same meeting as "not yet synced" while a
# prior POST for it is still in flight (each retry attempt can take up to
# ~7s across backoff delays), sending the same minuta more than once
# more than once. Guard on meeting id so only one POST per meeting runs
# at a time.
_sync_lock = threading.Lock()
_syncing_ids: set[int] = set()


def _safe_brain_title(title: str) -> str:
    """Limpia el título para The Brain, quitando prefijos de tipo [Type] y
    neutralizando dos puntos en el título antes de enviarlo al webhook.

    The receiver builds YAML frontmatter with the title; an unquoted colon
    (e.g. "Eleccion de asistente: Claude") can break the YAML parse. The colon
    is only replaced in the payload, not
    in the title shown in Plainspoken's own UI.
    """
    if not title:
        return "Reunión sin título"
    title = re.sub(r'^\[.*?\]\s*', '', title)
    return title.replace(": ", " - ").replace(":", " -").strip()


def _do_post(webhook_url: str, payload: dict) -> bool:
    """POST payload with up to 3 attempts and backoff. Returns True on success."""
    import httpx
    import certifi

    secret = config.get_webhook_secret()
    if not secret:
        print("[BrainSync] FLOW_WEBHOOK_SECRET is not configured; skipping sync")
        return False

    delays = [0, 2, 5]
    for attempt, delay in enumerate(delays):
        if delay:
            time.sleep(delay)
        try:
            with httpx.Client(verify=certifi.where()) as client:
                resp = client.post(
                    webhook_url,
                    json=payload,
                    headers={
                        "Content-Type": "application/json",
                        "X-Gitlab-Token": secret,
                    },
                    timeout=10
                )
                if 200 <= resp.status_code < 300:
                    return True
                print(f"[BrainSync] Attempt {attempt + 1}: HTTP {resp.status_code}")
        except Exception as e:
            print(f"[BrainSync] Attempt {attempt + 1} failed: {e}")
    return False


def _minuta_with_context(meeting) -> str:
    """Minuta con un encabezado de contexto (participantes, proposito, archivo
    del celular, duracion). El receptor del webhook ignora los
    campos extra del payload; en el texto quedan en la pagina y la busqueda
    del brain los encuentra ("reunion con Ana", "cliente X")."""
    parts = []
    # Las etiquetas por defecto ("Yo", "Participante") no dicen nada.
    people = [p for p in (meeting.mic_label, meeting.system_label)
              if p and p.strip().lower() not in ("yo", "participante", "ellos")]
    if people:
        parts.append(f"**Participantes:** {', '.join(people)}")
    if meeting.focus:
        parts.append(f"**Proposito:** {meeting.focus}")
    if meeting.source_file and meeting.source != "PC":
        parts.append(f"**Grabacion:** {Path(meeting.source_file).stem}")
    if meeting.duration_seconds:
        parts.append(f"**Duracion:** {round(meeting.duration_seconds / 60)} min")
    summary = meeting.summary or ""
    if not parts:
        return summary
    return " | ".join(parts) + "\n\n" + summary


def sync_meeting_to_brain(meeting, session, auto_commit: bool = True) -> bool:
    """POST meeting data to the brain webhook. Returns True on success.

    Payload: { id, title, date, source, minuta, transcript }
    Does nothing silently if brain_webhook_url is empty or meeting has no summary.
    Retries up to 3x with backoff on network errors.
    """
    webhook_url = config.get("brain_webhook_url")
    if not webhook_url or not webhook_url.strip():
        return False

    if not meeting.summary or not meeting.summary.strip():
        return False

    with _sync_lock:
        if meeting.id in _syncing_ids:
            print(f"[BrainSync] Meeting {meeting.id} already syncing, skipping duplicate")
            return False
        _syncing_ids.add(meeting.id)

    try:
        date_iso = meeting.created_at.isoformat() if meeting.created_at else ""
        payload = {
            "id": meeting.id,
            "title": _safe_brain_title(meeting.title),
            "date": date_iso,
            "source": meeting.source or "PC",
            "minuta": _minuta_with_context(meeting),
            "transcript": meeting.transcript or "",
            # Contexto para que los agentes del brain encuentren la reunion
            # por persona/cliente: el nombre del archivo del celular, el
            # proposito y quienes hablaron. Campos extra: el webhook de n8n
            # que no los use los ignora.
            # Solo el del celular dice algo (lo nombra el usuario); los de la
            # PC son WAVs temporales tipo tmp3d8doixx.
            "source_file": (Path(meeting.source_file).stem
                            if meeting.source_file and meeting.source != "PC" else ""),
            "focus": meeting.focus or "",
            "participants": [p for p in (meeting.mic_label, meeting.system_label) if p],
            "duration_minutes": round((meeting.duration_seconds or 0) / 60),
        }

        ok = _do_post(webhook_url, payload)
        if ok:
            meeting.synced_to_brain = True
            if auto_commit:
                session.commit()
            print(f"[BrainSync] Synced meeting {meeting.id}: {meeting.title!r}")
        else:
            print(f"[BrainSync] Failed to sync meeting {meeting.id} after 3 attempts")
        return ok
    finally:
        with _sync_lock:
            _syncing_ids.discard(meeting.id)


def sync_meeting_to_brain_bg(meeting_id: int):
    """Fire-and-forget: sync a single meeting in a background thread.
    Opens its own DB session so the caller's session can close safely.
    """
    def _run():
        from db.models import init_db, Meeting

        Session = init_db(str(config.DB_PATH))
        sess = Session()
        try:
            m = sess.query(Meeting).get(meeting_id)
            if m:
                sync_meeting_to_brain(m, sess)
        except Exception as e:
            print(f"[BrainSync] Background sync error for meeting {meeting_id}: {e}")
        finally:
            sess.close()

    threading.Thread(target=_run, daemon=True).start()


def sync_pending_on_startup():
    """Retry any meetings that have a summary but were not synced yet.
    Runs in a background thread; never blocks startup.
    """
    def _run():
        from db.models import init_db, Meeting

        webhook_url = config.get("brain_webhook_url")
        if not webhook_url or not webhook_url.strip():
            return

        Session = init_db(str(config.DB_PATH))
        session = Session()
        try:
            pending = (
                session.query(Meeting)
                .filter(
                    Meeting.synced_to_brain == False,
                    Meeting.summary != None,
                    Meeting.summary != "",
                    Meeting.status == "completed",
                )
                .all()
            )
            if not pending:
                return
            print(f"[BrainSync] {len(pending)} unsynced meeting(s) on startup, retrying...")
            any_synced = False
            for m in pending:
                if sync_meeting_to_brain(m, session, auto_commit=False):
                    any_synced = True
            if any_synced:
                session.commit()
        except Exception as e:
            print(f"[BrainSync] Startup sync error: {e}")
        finally:
            session.close()

    threading.Thread(target=_run, daemon=True).start()


def start_periodic_retry(interval_seconds: int = 180):
    """Background thread that retries unsynced meetings every interval_seconds.
    Runs for the lifetime of the process; never blocks.
    """
    def _run():
        while True:
            time.sleep(interval_seconds)
            webhook_url = config.get("brain_webhook_url")
            if not webhook_url or not webhook_url.strip():
                continue
            try:
                from db.models import init_db, Meeting

                Session = init_db(str(config.DB_PATH))
                session = Session()
                try:
                    pending = (
                        session.query(Meeting)
                        .filter(
                            Meeting.synced_to_brain == False,
                            Meeting.summary != None,
                            Meeting.summary != "",
                            Meeting.status == "completed",
                        )
                        .all()
                    )
                    if pending:
                        print(f"[BrainSync] Periodic retry: {len(pending)} unsynced meeting(s)")
                        any_synced = False
                        for m in pending:
                            if sync_meeting_to_brain(m, session, auto_commit=False):
                                any_synced = True
                        if any_synced:
                            session.commit()
                finally:
                    session.close()
            except Exception as e:
                print(f"[BrainSync] Periodic retry error: {e}")

    threading.Thread(target=_run, daemon=True).start()
