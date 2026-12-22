from fastapi.testclient import TestClient
from web import api


def test_welcome_page():
    client = TestClient(api.app)
    response = client.get("/start")
    assert response.status_code == 200
    assert "getUserMedia" in response.text


def test_local_audio_limits(monkeypatch):
    client = TestClient(api.app, base_url="http://localhost:5000")
    monkeypatch.setattr(api, "_origin_allowed", lambda origin: origin == "http://localhost:5000")
    path = "/api/first-dictation"
    headers = {"Content-Type": "audio/pcm", "Origin": "http://localhost:5000"}
    assert client.post(path, content=b"123").status_code == 403
    assert client.post(path, content=b"x" * 16000, headers=dict(headers, Origin="https://example.org")).status_code == 403
    assert client.post(path, content=b"123", headers=headers).status_code == 400
    assert client.post(path, content=b"x" * 2000000, headers=headers).status_code == 413
    monkeypatch.setattr(api.local_whisper, "transcribe_array", lambda samples, language, beam_size: language + str(len(samples)))
    result = client.post(path + "?language=en", headers=headers, content=b"x" * 16000)
    assert result.json() == {"text": "en8000"}


def test_type_without_clipboard(monkeypatch):
    from app import paste_service
    from pynput import keyboard
    typed = []
    monkeypatch.setattr(keyboard.Controller, "type", lambda self, text: typed.append(text))
    monkeypatch.setattr(paste_service, "_IS_WINDOWS", False)
    assert paste_service.paste_text("¡Hola!") == "keyboard"
    assert typed == ["¡Hola!"]


def test_portaudio_optional(monkeypatch):
    from app import recorder
    monkeypatch.setattr(recorder, "sd", None)
    assert recorder.list_devices() == {"mics": [], "speakers": []}
    assert not recorder.get_mic_status()["available"]
    ok, message = recorder.start(use_mic=True, use_system=False)
    assert not ok and "libportaudio2" in message
