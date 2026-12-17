"""Watcher: sin filas duplicadas por reinicio, tope de reintentos, identidad
tamano+mtime (auditoria 15-nov-2026)."""

import os
import pathlib
import tempfile

import pytest

import config
from app import watcher
from db.models import Meeting, ProcessedFile, init_db


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DB_PATH", pathlib.Path(tempfile.mkdtemp()) / "w.db")
    monkeypatch.setattr(watcher, "Session", None)
    monkeypatch.setattr(watcher, "_wait_for_stable_file", lambda *a, **k: True)
    monkeypatch.setattr(watcher, "sync_meeting_to_brain_bg", lambda i: None)
    monkeypatch.setattr(watcher.llm_service, "generate_summary", lambda *a, **k: "minuta")
    monkeypatch.setattr(watcher.llm_service, "generate_title", lambda *a, **k: "tema")
    folder = tmp_path / "Recordings"
    folder.mkdir()
    return folder


def _meetings():
    s = init_db(str(config.DB_PATH))()
    try:
        return s.query(Meeting).order_by(Meeting.id).all(), s.query(ProcessedFile).all()
    finally:
        s.close()


def test_fallo_reusa_la_fila_y_tras_3_intentos_se_marca_failed(env, monkeypatch):
    f = env / "Reunion con Ana.mp3"
    f.write_bytes(b"audio")

    def boom(path):
        raise RuntimeError("groq caido")

    monkeypatch.setattr(watcher.whisper_service, "transcribe_audio", boom)

    # Intentos 1 y 2: cada "reinicio" reencola, pero la fila es la misma.
    for _ in range(2):
        watcher.process_audio_file(str(f))
        assert f.exists()  # bajo el tope no se renombra
    ms, pfs = _meetings()
    assert len(ms) == 1 and ms[0].status == "error"
    assert pfs[0].attempts == 2 and pfs[0].done is False

    # Intento 3: se da por perdido.
    watcher.process_audio_file(str(f))
    ms, pfs = _meetings()
    assert len(ms) == 1
    assert ms[0].status == "error"
    assert "3 intentos" in ms[0].title
    assert not f.exists()
    failed = env / "Reunion con Ana.failed.mp3"
    assert failed.exists()
    assert ms[0].source_file == str(failed)

    # Ya no se reencola: ni el scan de arranque ni un evento directo.
    queued = []
    monkeypatch.setattr(watcher, "_submit_process", lambda p: queued.append(p))
    watcher.scan_and_process_existing(str(env))
    assert queued == []
    watcher.process_audio_file(str(failed))
    assert len(_meetings()[0]) == 1


def test_fallo_definitivo_aunque_no_se_pueda_renombrar(env, monkeypatch):
    f = env / "x.mp3"
    f.write_bytes(b"audio")
    monkeypatch.setattr(watcher.whisper_service, "transcribe_audio",
                        lambda p: (_ for _ in ()).throw(RuntimeError("no")))
    monkeypatch.setattr(watcher, "_rename_failed", lambda p: None)
    for _ in range(3):
        watcher.process_audio_file(str(f))
    queued = []
    monkeypatch.setattr(watcher, "_submit_process", lambda p: queued.append(p))
    watcher.scan_and_process_existing(str(env))
    assert queued == []  # ProcessedFile con attempts >= 3 lo frena


def test_archivo_nuevo_con_nombre_viejo_se_procesa(env, monkeypatch):
    monkeypatch.setattr(watcher.whisper_service, "transcribe_audio",
                        lambda p: ("hola mundo", 5.0))
    f = env / "nota.m4a"
    f.write_bytes(b"primero")
    watcher.process_audio_file(str(f))
    assert (env / "nota.processed.m4a").exists() and not f.exists()
    assert len(_meetings()[0]) == 1

    # Otro archivo reutiliza el nombre: antes ProcessedFile (solo por ruta) lo ignoraba.
    f.write_bytes(b"segundo audio mas largo")
    queued = []
    monkeypatch.setattr(watcher, "_submit_process", lambda p: queued.append(p))
    watcher.scan_and_process_existing(str(env))
    assert queued == [str(f)]
    watcher.process_audio_file(str(f))
    ms, pfs = _meetings()
    assert len(ms) == 2 and len(pfs) == 1  # upsert: sigue habiendo una fila por ruta
    assert pfs[0].file_size == len(b"segundo audio mas largo")


def test_mismo_archivo_ya_procesado_no_se_reprocesa(env, monkeypatch):
    monkeypatch.setattr(watcher.whisper_service, "transcribe_audio",
                        lambda p: ("texto", 1.0))
    f = env / "a.mp3"
    f.write_bytes(b"abc")
    # Simula un rename fallido: el archivo sigue ahi tras procesarse.
    monkeypatch.setattr(watcher, "_rename_processed", lambda p: None)
    watcher.process_audio_file(str(f))
    queued = []
    monkeypatch.setattr(watcher, "_submit_process", lambda p: queued.append(p))
    watcher.scan_and_process_existing(str(env))
    assert queued == []
    assert watcher.is_processed(str(f), watcher._file_identity(f)) is True
    os.utime(f, (1_000_000_000, 1_000_000_000))  # mtime distinto = otro archivo
    assert watcher.is_processed(str(f), watcher._file_identity(f)) is False
