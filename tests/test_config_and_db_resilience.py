"""settings.json atomico con respaldo; SQLite en WAL con engine unico."""

import json
import sqlite3
import threading

import pytest

import config
from db import models


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(config, "_cache", None)
    return tmp_path / "settings.json"


def test_defaults_nuevos():
    assert config._DEFAULTS["dictation_max_seconds"] == 600
    assert config._DEFAULTS["cleanup_timeout_seconds"] == 1.5


def test_update_escribe_atomico_y_deja_bak(settings):
    config.update({"language": "en"})
    assert json.loads(settings.read_text(encoding="utf-8"))["language"] == "en"
    bak = settings.with_name("settings.json.bak")
    assert json.loads(bak.read_text(encoding="utf-8"))["language"] == "en"
    assert not settings.with_name("settings.json.tmp").exists()


def test_archivo_corrupto_se_recupera_del_bak(settings, capsys):
    config.update({"language": "fr", "groq_api_key": "k"})
    settings.write_text('{"language": "fr", "groq_', encoding="utf-8")  # cortado
    config.reload()
    assert config.get("language") == "fr"
    assert config.get("groq_api_key") == "k"
    # Se restauro el archivo principal y se conservo el roto para inspeccion.
    assert json.loads(settings.read_text(encoding="utf-8"))["language"] == "fr"
    assert settings.with_name("settings.json.corrupt").exists()
    assert "CORRUPTO" in capsys.readouterr().out


def test_archivo_vacio_sin_bak_usa_defaults_sin_lanzar(settings):
    settings.write_text("", encoding="utf-8")
    config.reload()
    assert config.get("whisper_model") == config._DEFAULTS["whisper_model"]


def test_corrupto_y_bak_corrupto_usa_defaults(settings):
    settings.write_text("{{", encoding="utf-8")
    settings.with_name("settings.json.bak").write_text("[1, 2]", encoding="utf-8")
    config.reload()
    assert config.get("language") == config._DEFAULTS["language"]


def test_updates_concurrentes_no_corrompen(settings):
    config.update({"language": "es"})

    def worker(i):
        for j in range(15):
            config.update({f"k{i}": j})

    ts = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    data = json.loads(settings.read_text(encoding="utf-8"))  # parsea: no quedo a medias
    assert all(data[f"k{i}"] == 14 for i in range(6))


# ---------------------------------------------------------------------------
# DB
# ---------------------------------------------------------------------------
def test_init_db_es_idempotente_y_comparte_engine(tmp_path, monkeypatch):
    path = str(tmp_path / "a.db")
    calls = []
    real = models._run_migrations
    monkeypatch.setattr(models, "_run_migrations", lambda e: (calls.append(1), real(e)))
    s1 = models.init_db(path)
    s2 = models.init_db(path)
    assert s1 is s2
    assert len(calls) == 1
    assert models.get_engine(path) is models.get_engine(path)
    assert models.init_db(str(tmp_path / "b.db")) is not s1  # otro archivo, otro engine


def test_wal_y_busy_timeout_en_cada_conexion(tmp_path):
    Session = models.init_db(str(tmp_path / "w.db"))
    for _ in range(2):
        s = Session()
        try:
            assert s.execute(models.text("PRAGMA journal_mode")).scalar() == "wal"
            assert s.execute(models.text("PRAGMA busy_timeout")).scalar() == 5000
        finally:
            s.close()


def test_migracion_agrega_columnas_a_una_db_vieja(tmp_path):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE meetings (id INTEGER PRIMARY KEY, title VARCHAR(255))")
    con.execute("CREATE TABLE processed_files (id INTEGER PRIMARY KEY, "
                "file_path VARCHAR(500) NOT NULL UNIQUE, meeting_id INTEGER, processed_at DATETIME)")
    con.execute("INSERT INTO processed_files (file_path) VALUES ('C:/x.mp3')")
    con.commit()
    con.close()
    models.init_db(str(path))
    con = sqlite3.connect(path)
    cols = {r[1] for r in con.execute("PRAGMA table_info(meetings)")}
    pcols = {r[1] for r in con.execute("PRAGMA table_info(processed_files)")}
    done = con.execute("SELECT done, attempts FROM processed_files").fetchone()
    con.close()
    assert {"live_transcript", "template", "synced_to_brain"} <= cols
    assert {"file_size", "file_mtime", "attempts", "done"} <= pcols
    assert done == (1, 0)  # historico queda como "procesado"


def test_migracion_solo_ignora_duplicate_column(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(models, "_MIGRATIONS", [
        ("meetings", "ALTER TABLE meetings ADD COLUMN focus TEXT"),       # ya existe
        ("nope", "ALTER TABLE tabla_inexistente ADD COLUMN x TEXT"),     # error real
    ])
    models.init_db(str(tmp_path / "m.db"))
    out = capsys.readouterr().out
    assert "tabla_inexistente" in out        # el error real se loguea
    assert "focus" not in out                # duplicate column: silencioso
