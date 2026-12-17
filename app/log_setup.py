"""
Plainspoken - Logging configuration.
Redirects all prints and errors to logs/flow.log with daily rotation.
"""

import faulthandler
import logging
import sys
from pathlib import Path
from logging.handlers import TimedRotatingFileHandler

LOG_DIR = Path(__file__).parent.parent / "logs"

# Holds the crash.log file handle so it survives GC (faulthandler keeps a
# reference to the fd, not the Python object).
_crash_log_file = None


def setup_logging():
    """Configure logging to file + console. Call once at startup."""
    LOG_DIR.mkdir(exist_ok=True)
    log_file = LOG_DIR / "flow.log"

    # Root logger
    root = logging.getLogger()
    root.setLevel(logging.INFO)

    # File handler: rotate daily, keep 14 days
    fh = TimedRotatingFileHandler(
        str(log_file),
        when="midnight",
        interval=1,
        backupCount=14,
        encoding="utf-8",
    )
    fh.setLevel(logging.INFO)
    fh.setFormatter(logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    ))
    root.addHandler(fh)

    # Console handler (for when running with a terminal)
    ch = logging.StreamHandler(sys.stdout)
    ch.setLevel(logging.INFO)
    ch.setFormatter(logging.Formatter("[%(levelname)s] %(message)s"))
    root.addHandler(ch)

    # Redirect print() to logger via stdout/stderr override
    sys.stdout = _LogWriter(logging.getLogger("stdout"), logging.INFO)
    sys.stderr = _LogWriter(logging.getLogger("stderr"), logging.ERROR)

    logging.info("Logging initialized: %s", log_file)

    # Crash logging: faulthandler needs a real fd, so it gets its own file
    # handle (not the _LogWriter stdout/stderr shim). Kept as a module-level
    # global so it isn't garbage-collected and closed underneath faulthandler.
    global _crash_log_file
    try:
        crash_file = open(LOG_DIR / "crash.log", "a", encoding="utf-8")
        faulthandler.enable(file=crash_file)
        _crash_log_file = crash_file
    except Exception as e:
        logging.warning("No se pudo habilitar faulthandler: %s", e)


class _LogWriter:
    """File-like object that forwards write() calls to a logger."""
    def __init__(self, logger, level):
        self._logger = logger
        self._level = level
        self._buf = ""

    def write(self, msg):
        if msg and msg.strip():
            for line in msg.rstrip().split("\n"):
                self._logger.log(self._level, line)

    def flush(self):
        pass

    def isatty(self):
        return False
