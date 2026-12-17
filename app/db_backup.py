"""
Plainspoken - Backup automatico de db/flow.db.

Copia la base con la API `sqlite3.Connection.backup()` (consistente aunque
alguien este escribiendo en ese momento; copiar el archivo a mano durante un
write deja una DB corrupta) a db/backups/flow-YYYY-MM-DD.db, una vez al dia,
y borra las mas viejas que RETENTION_DAYS.

Se dispara al arrancar Plainspoken y cada 24h; si ya existe el backup de hoy, no hace
nada. Nunca lanza: un backup fallido no puede tumbar la app.
"""

import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import config

RETENTION_DAYS = 14
INTERVAL_SECONDS = 24 * 60 * 60
BACKUP_DIR = config.DB_PATH.parent / "backups"


def _backup_path(day: datetime | None = None) -> Path:
    day = day or datetime.now()
    return BACKUP_DIR / f"flow-{day.strftime('%Y-%m-%d')}.db"


def run_backup() -> Path | None:
    """Hace el backup de hoy si no existe. Devuelve la ruta o None."""
    try:
        if not config.DB_PATH.exists():
            return None
        target = _backup_path()
        if target.exists():
            return None

        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        # Se escribe a un .tmp y se renombra: si el proceso muere a mitad, no
        # queda un backup truncado con nombre de backup bueno.
        tmp = target.with_suffix(".tmp")
        src = sqlite3.connect(str(config.DB_PATH))
        try:
            dst = sqlite3.connect(str(tmp))
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        tmp.replace(target)
        print(f"[Backup] DB respaldada en {target}")
        return target
    except Exception as e:
        print(f"[Backup] Error respaldando la DB (ignorado): {e}")
        return None


def prune_old() -> int:
    """Borra backups mas viejos que RETENTION_DAYS. Devuelve cuantos borro."""
    removed = 0
    try:
        if not BACKUP_DIR.exists():
            return 0
        cutoff = datetime.now() - timedelta(days=RETENTION_DAYS)
        for path in BACKUP_DIR.glob("flow-*.db"):
            try:
                stamp = datetime.strptime(path.stem.replace("flow-", ""), "%Y-%m-%d")
            except ValueError:
                continue  # nombre raro: no es nuestro, no se toca
            if stamp < cutoff:
                path.unlink()
                removed += 1
        if removed:
            print(f"[Backup] {removed} backups viejos borrados (>{RETENTION_DAYS} dias)")
    except Exception as e:
        print(f"[Backup] Error limpiando backups viejos (ignorado): {e}")
    return removed


def start_backup_thread():
    """Backup al arranque y luego cada 24h, en un daemon thread."""

    def _run():
        while True:
            run_backup()
            prune_old()
            time.sleep(INTERVAL_SECONDS)

    threading.Thread(target=_run, daemon=True).start()
