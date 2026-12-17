"""Plainspoken - logica de datos para el Home: stats de la semana, racha de dias,
y el feed de actividad unificado (dictados + reuniones). Funciones puras que
reciben una Session ya abierta - las abre/cierra quien las llama
(web/api.py), igual que el resto del codebase."""

from datetime import datetime, timedelta, timezone

from db.models import Dictation, Meeting


def _week_ago() -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=7)


def words_dictated_this_week(session) -> int:
    rows = session.query(Dictation.word_count).filter(
        Dictation.created_at >= _week_ago()
    ).all()
    return sum(w or 0 for (w,) in rows)


def meeting_minutes_this_week(session) -> float:
    rows = session.query(Meeting.duration_seconds).filter(
        Meeting.created_at >= _week_ago(),
        Meeting.status == "completed",
    ).all()
    total_seconds = sum(d or 0 for (d,) in rows)
    return round(total_seconds / 60, 1)


def day_streak(session) -> int:
    """Dias consecutivos con al menos un dictado o una reunion, terminando
    hoy o ayer (si hoy todavia no hubo actividad, la racha no se corta por
    eso solo)."""
    from sqlalchemy import func
    from datetime import date

    def _parse(d):
        if isinstance(d, date):
            return d
        if isinstance(d, str):
            return date.fromisoformat(d)
        return d

    dictation_dates = {_parse(d) for (d,) in session.query(func.date(Dictation.created_at)).distinct().all() if d}
    meeting_dates = {_parse(d) for (d,) in session.query(func.date(Meeting.created_at)).distinct().all() if d}
    active_dates = dictation_dates | meeting_dates
    if not active_dates:
        return 0

    today = datetime.now(timezone.utc).date()
    start = today if today in active_dates else today - timedelta(days=1)
    if start not in active_dates:
        return 0

    streak = 0
    cursor = start
    while cursor in active_dates:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def recent_activity(session, limit: int = 20) -> list[dict]:
    # Solo las columnas que se usan: Meeting.transcript/summary/live_transcript
    # pueden pesar cientos de KB en reuniones largas y esto corre en cada
    # carga del Home.
    dictations = session.query(
        Dictation.id, Dictation.text, Dictation.created_at
    ).order_by(Dictation.created_at.desc()).limit(limit).all()
    meetings = session.query(
        Meeting.id, Meeting.title, Meeting.created_at
    ).order_by(Meeting.created_at.desc()).limit(limit).all()

    items = []
    for d_id, d_text, d_created_at in dictations:
        preview = (d_text or "")[:120]
        items.append({"type": "dictation", "id": d_id, "preview": preview, "timestamp": d_created_at})
    for m_id, m_title, m_created_at in meetings:
        preview = m_title or "Reunion sin titulo"
        items.append({"type": "meeting", "id": m_id, "preview": preview, "timestamp": m_created_at})

    items.sort(key=lambda a: a["timestamp"], reverse=True)
    return items[:limit]
