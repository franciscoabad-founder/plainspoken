"""Tests del backup automatico de la DB."""

import sqlite3
from datetime import datetime, timedelta

import pytest

import config
from app import db_backup


@pytest.fixture
def db(tmp_path, monkeypatch):
    """DB de juguete con una tabla, y BACKUP_DIR apuntando al tmp."""
    db_path = tmp_path / "flow.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    conn.execute("INSERT INTO t (v) VALUES ('hola')")
    conn.commit()
    conn.close()

    monkeypatch.setattr(config, "DB_PATH", db_path)
    monkeypatch.setattr(db_backup, "BACKUP_DIR", tmp_path / "backups")
    return db_path


def test_backup_crea_una_copia_legible(db):
    target = db_backup.run_backup()
    assert target is not None and target.exists()

    conn = sqlite3.connect(str(target))
    try:
        assert conn.execute("SELECT v FROM t").fetchone()[0] == "hola"
    finally:
        conn.close()


def test_backup_es_idempotente_el_mismo_dia(db):
    first = db_backup.run_backup()
    assert first is not None
    assert db_backup.run_backup() is None, "no debe rehacer el backup del dia"


def test_sin_db_no_hace_nada(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "no-existe.db")
    monkeypatch.setattr(db_backup, "BACKUP_DIR", tmp_path / "backups")
    assert db_backup.run_backup() is None


def test_prune_borra_los_viejos_y_respeta_los_recientes(db):
    db_backup.run_backup()
    old = db_backup.BACKUP_DIR / (
        "flow-" + (datetime.now() - timedelta(days=40)).strftime("%Y-%m-%d") + ".db"
    )
    recent = db_backup.BACKUP_DIR / (
        "flow-" + (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d") + ".db"
    )
    old.write_bytes(b"x")
    recent.write_bytes(b"x")

    assert db_backup.prune_old() == 1
    assert not old.exists()
    assert recent.exists()


def test_prune_no_toca_archivos_ajenos(db):
    db_backup.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    intruso = db_backup.BACKUP_DIR / "flow-manual.db"
    intruso.write_bytes(b"x")

    db_backup.prune_old()
    assert intruso.exists()


def test_no_deja_tmp_al_terminar(db):
    db_backup.run_backup()
    assert list(db_backup.BACKUP_DIR.glob("*.tmp")) == []
