"""Regresion del comando de voz de vocabulario en process_audio.

Bug real del 2026-09-04: el bloque de comandos de voz usaba `re.search` sin
`import re` en app/dictation.py. Cada dictado transcribia bien y despues el
thread de process_audio moria con NameError ANTES de pegar nada: para el
usuario el hotkey "no funcionaba", aunque el listener y Groq estaban sanos.
"""
from unittest.mock import patch

import pytest


@pytest.fixture
def dictation(monkeypatch):
    from app import dictation as d

    d.overlay = None
    monkeypatch.setattr(d.whisper_service, "transcribe_audio", lambda path, language=None: ("hola mundo", 1.0))
    monkeypatch.setattr(d, "_get_active_window_title", lambda: "test")
    monkeypatch.setattr(d, "_save_to_inbox", lambda item: None)
    monkeypatch.setattr(d.live_learning, "observe_after_paste", lambda text, **k: None)
    return d


def _settings(**over):
    base = {
        "voice_commands_enabled": True,
        "cleanup_before_paste": False,
        "cleanup_enabled": False,
        "paste_enabled": True,
    }
    base.update(over)
    return lambda key, default=None: base.get(key, default)


def test_process_audio_no_revienta_con_voice_commands_habilitado(dictation, monkeypatch):
    """Con voice_commands_enabled el texto normal debe llegar al pegado."""
    monkeypatch.setattr(dictation.config, "get", _settings())
    monkeypatch.setattr(dictation.vocabulary, "apply_vocabulary", lambda t: t)
    pasted = []
    monkeypatch.setattr(
        dictation.paste_service, "paste_text",
        lambda text: pasted.append(text) or "clipboard",
    )
    with patch.object(dictation.threading, "Thread") as thr:
        thr.return_value.start = lambda: None
        dictation.process_audio(b"wav")
    assert pasted == ["hola mundo"]


def test_comando_de_voz_agrega_vocabulario_sin_pegar(dictation, monkeypatch):
    monkeypatch.setattr(dictation.config, "get", _settings())
    monkeypatch.setattr(
        dictation.whisper_service, "transcribe_audio",
        lambda path, language=None: ("Plainspoken aprende: jolpraize se escribe Hult Prize", 2.0),
    )
    added = []
    monkeypatch.setattr(
        dictation.vocabulary, "add_vocabulary_pair",
        lambda w, c, source="voice": added.append((w, c)) or (True, "ok"),
    )
    pasted = []
    monkeypatch.setattr(
        dictation.paste_service, "paste_text",
        lambda text: pasted.append(text) or "clipboard",
    )
    with patch.object(dictation.threading, "Thread") as thr:
        thr.return_value.start = lambda: None
        dictation.process_audio(b"wav")
    assert added == [("jolpraize", "Hult Prize")]
    assert pasted == []


def test_comando_de_voz_acepta_wake_word_plainspoken(dictation, monkeypatch):
    """El wake word nuevo funciona igual que el viejo ("Plainspoken ...")."""
    monkeypatch.setattr(dictation.config, "get", _settings())
    monkeypatch.setattr(
        dictation.whisper_service, "transcribe_audio",
        lambda path, language=None: ("Plainspoken aprende: jolpraize se escribe Hult Prize", 2.0),
    )
    added = []
    monkeypatch.setattr(
        dictation.vocabulary, "add_vocabulary_pair",
        lambda w, c, source="voice": added.append((w, c)) or (True, "ok"),
    )
    pasted = []
    monkeypatch.setattr(
        dictation.paste_service, "paste_text",
        lambda text: pasted.append(text) or "clipboard",
    )
    with patch.object(dictation.threading, "Thread") as thr:
        thr.return_value.start = lambda: None
        dictation.process_audio(b"wav")
    assert added == [("jolpraize", "Hult Prize")]
    assert pasted == []
