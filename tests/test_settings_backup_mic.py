from fastapi.testclient import TestClient
from web.api import app

client = TestClient(app)


def test_settings_update_accepts_backup_mic(monkeypatch):
    import config
    saved = {}
    monkeypatch.setattr(config, "update", lambda d: saved.update(d))
    r = client.put("/api/settings", json={"dictation_backup_mic_name": "Microphone Array (Realtek)"})
    assert r.status_code == 200
    assert saved["dictation_backup_mic_name"] == "Microphone Array (Realtek)"


def test_get_settings_lists_input_devices(monkeypatch):
    import web.api as api
    monkeypatch.setattr(api, "_list_input_device_names", lambda: ["Mic A", "Mic B"])
    r = client.get("/api/settings")
    assert r.status_code == 200
    assert isinstance(r.json().get("input_devices"), list)


def test_get_settings_input_devices_failsafe(monkeypatch):
    import web.api as api

    def boom():
        raise RuntimeError("no audio backend")

    monkeypatch.setattr(api, "_list_input_device_names", boom)
    r = client.get("/api/settings")
    assert r.status_code == 200
    assert r.json()["input_devices"] == []
