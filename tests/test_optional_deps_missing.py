"""Contrato de dependencias opcionales: Plainspoken debe importar sus modulos
de arranque aunque falten websockets, onnxruntime, livekit, sherpa_onnx o
rapidfuzz (README, "Configuration and optional dependencies")."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OPTIONAL = ["websockets", "websockets.sync", "websockets.sync.client",
            "onnxruntime", "livekit", "livekit.rtc", "sherpa_onnx", "rapidfuzz"]

SCRIPT = f"""
import sys
for name in {OPTIONAL!r}:
    sys.modules[name] = None  # import -> ImportError
import config, run
import app.dictation, app.watcher, app.brain_sync, app.live_transcript
import app.meeting_pipeline, app.meeting_merge, app.echo_cancel, app.diarization
import app.stt.elevenlabs_realtime
import web.api
from app import meeting_merge
assert meeting_merge.fuzz.partial_ratio("hola mundo", "dijo hola mundo ayer") >= 90
from app import diarization, echo_cancel
print("OK")
"""


def test_startup_imports_without_optional_deps():
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    r = subprocess.run([sys.executable, "-c", SCRIPT], cwd=ROOT, capture_output=True,
                       text=True, timeout=180, creationflags=flags)
    assert r.returncode == 0, r.stderr[-3000:]
    assert "OK" in r.stdout
