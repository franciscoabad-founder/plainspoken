"""
Plainspoken - SQLite database models via SQLAlchemy.
"""

import threading
from datetime import datetime, timezone
from sqlalchemy import (
    event,
    Column,
    Integer,
    String,
    Text,
    Float,
    Boolean,
    DateTime,
    create_engine,
    text,
)
from sqlalchemy.orm import declarative_base, sessionmaker

Base = declarative_base()


class Dictation(Base):
    __tablename__ = "dictations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    text = Column(Text, nullable=False)
    raw_text = Column(Text, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    source = Column(String(50), default="dictation")  # dictation, inbox
    was_pasted = Column(Boolean, default=False)
    app_target = Column(String(255), nullable=True)
    duration_seconds = Column(Float, nullable=True)
    word_count = Column(Integer, nullable=True)


class Meeting(Base):
    __tablename__ = "meetings"

    id = Column(Integer, primary_key=True, autoincrement=True)
    title = Column(String(255), nullable=True)
    transcript = Column(Text, nullable=True)
    summary = Column(Text, nullable=True)
    duration_seconds = Column(Float, nullable=True)
    source = Column(String(50), default="PC")  # PC, Celular
    source_file = Column(String(500), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    status = Column(String(50), default="completed")  # recording, processing, completed, error
    synced_to_brain = Column(Boolean, default=False)
    channels = Column(String(20), nullable=True)  # mic, system, both
    mic_label = Column(String(100), nullable=True)
    system_label = Column(String(100), nullable=True)
    # Why the recording ended: manual, silence, max_duration, audio_error,
    # crash_recovered. NULL for uploads/watcher meetings.
    stop_reason = Column(String(50), nullable=True)
    focus = Column(Text, nullable=True)
    # Notas que el usuario escribe a mano DURANTE la reunion (ventana de notas,
    # estilo Granola). Son la guia principal de la minuta: lo que el anoto pesa
    # mas que lo que el LLM decida resumir del transcript.
    live_notes = Column(Text, nullable=True)
    # Transcripcion en vivo (chunks de ~20s, beam_size=1). Se sobrescribe con
    # la transcripcion final al terminar; sobrevive F5/crash mientras tanto.
    live_transcript = Column(Text, nullable=True)
    # Nombre del prompt de minuta usado (prompts/minuta*.txt). NULL = "minuta".
    template = Column(String(100), nullable=True)


class Note(Base):
    __tablename__ = "notes"

    id = Column(Integer, primary_key=True, autoincrement=True)
    title = Column(String(255), nullable=True)
    content = Column(Text, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                        onupdate=lambda: datetime.now(timezone.utc))


class Vocabulary(Base):
    __tablename__ = "vocabulary"

    id = Column(Integer, primary_key=True, autoincrement=True)
    wrong_text = Column(String(255), nullable=False)
    correct_text = Column(String(255), nullable=False)
    source = Column(String(50), default="manual")  # manual, auto, auto_suppress
    protected = Column(Boolean, default=False)
    times_applied = Column(Integer, default=0)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    last_used_at = Column(DateTime, nullable=True)
    # entry_type "replace" (default): wrong_text -> correct_text, applied immediately.
    # entry_type "suppress": phrase the user deleted from a dictation (candidate
    # hallucinated insertion). Requires 2 independent deletions before "confirmed"
    # flips true and apply_vocabulary() starts stripping it, so one one-off
    # stylistic edit can't nuke a real word out of future transcriptions.
    entry_type = Column(String(20), nullable=False, default="replace")
    confirmed = Column(Boolean, nullable=False, default=True)


class CorrectionLog(Base):
    __tablename__ = "corrections_log"

    id = Column(Integer, primary_key=True, autoincrement=True)
    dictation_id = Column(Integer, nullable=True)
    original_text = Column(Text, nullable=False)
    edited_text = Column(Text, nullable=False)
    timestamp = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class ProcessedFile(Base):
    __tablename__ = "processed_files"

    id = Column(Integer, primary_key=True, autoincrement=True)
    file_path = Column(String(500), unique=True, nullable=False)
    meeting_id = Column(Integer, nullable=True)
    processed_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    # Identidad del archivo cuando se proceso (NULL en filas viejas = "cualquiera").
    # Sin esto, un archivo NUEVO que reusa un nombre ya procesado se ignoraba.
    file_size = Column(Integer, nullable=True)
    file_mtime = Column(Float, nullable=True)
    # done=True: procesado. done=False: intento fallido; tras N intentos el
    # watcher deja de reintentar (ver app/watcher.py).
    attempts = Column(Integer, nullable=False, default=0)
    done = Column(Boolean, nullable=False, default=True)


# (tabla, DDL). Se aplican con ALTER TABLE; solo se ignora "duplicate column".
_MIGRATIONS = [
    ("meetings", "ALTER TABLE meetings ADD COLUMN synced_to_brain BOOLEAN NOT NULL DEFAULT 0"),
    ("meetings", "ALTER TABLE meetings ADD COLUMN channels VARCHAR(20)"),
    ("meetings", "ALTER TABLE meetings ADD COLUMN mic_label VARCHAR(100)"),
    ("meetings", "ALTER TABLE meetings ADD COLUMN system_label VARCHAR(100)"),
    ("meetings", "ALTER TABLE meetings ADD COLUMN stop_reason VARCHAR(50)"),
    ("meetings", "ALTER TABLE meetings ADD COLUMN focus TEXT"),
    ("meetings", "ALTER TABLE meetings ADD COLUMN live_notes TEXT"),
    ("meetings", "ALTER TABLE meetings ADD COLUMN live_transcript TEXT"),
    ("meetings", "ALTER TABLE meetings ADD COLUMN template VARCHAR(100)"),
    ("vocabulary", "ALTER TABLE vocabulary ADD COLUMN entry_type VARCHAR(20) NOT NULL DEFAULT 'replace'"),
    # SQLite backfills existing rows with the literal default, so every
    # pre-existing (manual/replace) entry stays active exactly as before.
    ("vocabulary", "ALTER TABLE vocabulary ADD COLUMN confirmed BOOLEAN NOT NULL DEFAULT 1"),
    ("processed_files", "ALTER TABLE processed_files ADD COLUMN file_size INTEGER"),
    ("processed_files", "ALTER TABLE processed_files ADD COLUMN file_mtime FLOAT"),
    ("processed_files", "ALTER TABLE processed_files ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0"),
    ("processed_files", "ALTER TABLE processed_files ADD COLUMN done BOOLEAN NOT NULL DEFAULT 1"),
]

# Un engine (y un sessionmaker) por archivo de DB y por proceso: antes cada
# init_db() creaba un engine nuevo y re-corria las migraciones (brain_sync lo
# llamaba cada 180 s).
_init_lock = threading.RLock()
_engines: dict = {}
_sessionmakers: dict = {}


def _make_engine(db_path: str):
    engine = create_engine(
        f"sqlite:///{db_path}", echo=False, connect_args={"timeout": 5}
    )

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        try:
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=5000")
            cur.execute("PRAGMA synchronous=NORMAL")
        finally:
            cur.close()

    return engine


def _run_migrations(engine) -> None:
    for _table, ddl in _MIGRATIONS:
        with engine.connect() as conn:
            try:
                conn.execute(text(ddl))
                conn.commit()
            except Exception as e:
                conn.rollback()
                if "duplicate column" in str(e).lower():
                    continue  # ya existe: caso normal en cada arranque tras el primero
                print(f"[DB] Migracion fallo ({ddl}): {e}")


def init_db(db_path: str) -> sessionmaker:
    key = str(db_path)
    with _init_lock:
        cached = _sessionmakers.get(key)
        if cached is not None:
            return cached
        engine = _make_engine(key)
        Base.metadata.create_all(engine)
        _run_migrations(engine)
        _engines[key] = engine
        _sessionmakers[key] = sessionmaker(bind=engine)
        return _sessionmakers[key]


def get_engine(db_path: str):
    key = str(db_path)
    with _init_lock:
        engine = _engines.get(key)
        if engine is None:
            init_db(key)
            engine = _engines[key]
        return engine
