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
    assert "getUserMedia" in client.get("/start").text
    assert client.get("/api/dictation/inbox").json()["total"] == 0
    text, duration = whisper_service.transcribe_audio_local(sys.argv[1], language="en")
    assert duration > 2 and "meeting" in text.lower() and "tomorrow" in text.lower(), text
    import av
    import numpy as np
    from faster_whisper.audio import decode_audio

    pcm = (decode_audio(sys.argv[1]) * 32767).astype("<i2")
    result = client.post("http://localhost:5000/api/first-dictation?language=en",
                         headers={"Origin": "http://localhost:5000", "Content-Type": "audio/pcm"},
                         content=pcm.tobytes())
    assert "tomorrow" in result.json()["text"].lower(), result.text
    assert client.get("/api/dictation/inbox").json()["total"] == 0
    print("Local speech recognition OK", av.__version__, duration)
