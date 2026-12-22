"""Run from an installed distribution, in CI only. Use synthetic speech."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path.cwd()))
import run  # registers the Windows DLL paths before importing Whisper
import config
from app import whisper_service
from web.api import app
from fastapi.testclient import TestClient

assert config.get("whisper_device") == "cpu"
assert config.get("whisper_model") == "base"
with TestClient(app) as client:
    assert client.get("/").status_code == 200
    assert client.get("/api/dictation/inbox").json()["total"] == 0
    text, duration = whisper_service.transcribe_audio_local(sys.argv[1], language="en")
    assert duration > 2 and "meeting" in text.lower() and "tomorrow" in text.lower(), text
    print("Local speech recognition OK", duration)
