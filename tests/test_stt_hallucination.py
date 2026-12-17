"""Filtros anti-alucinacion: 32 'Gracias.' y 5 '¡Suscríbete al canal!' en el
inbox de dictados que el usuario nunca dijo (silencio al soltar el hotkey)."""
import wave
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from app.stt import hallucination as h


@pytest.fixture(autouse=True)
def _no_vocab_db(monkeypatch):
    """_vocab_prompt() leeria la DB real de vocabulario; en tests no."""
    from app.stt import cloud_groq
    monkeypatch.setattr(cloud_groq, "_vocab_prompt", lambda: "")


def _wav(path, samples, sr=16000):
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(samples.astype(np.int16).tobytes())


def _tone(seconds, amp=3000, sr=16000):
    t = np.arange(int(seconds * sr)) / sr
    return np.sin(2 * np.pi * 200 * t) * amp


def test_frases_conocidas_normalizadas():
    for t in ["Gracias.", "¡Gracias!", "¡Suscríbete al canal!", "Música", "Thank you."]:
        assert h.is_known_hallucination(t), t
    assert not h.is_known_hallucination("Gracias por el informe de ventas")


def test_strip_known_solo_en_audio_corto():
    assert h.strip_known("Gracias.", 1.0) == ""
    assert h.strip_known("Gracias.", 12.0, voiced=6.0) == "Gracias."  # lo dijo de verdad
    assert h.strip_known("Hola equipo", 1.0) == "Hola equipo"


def test_voiced_seconds_distingue_silencio_de_voz(tmp_path):
    ruido = np.random.default_rng(0).normal(0, 60, 16000)  # mic en silencio
    _wav(tmp_path / "s.wav", ruido)
    assert h.voiced_seconds_wav(str(tmp_path / "s.wav")) < h.MIN_VOICED_SECONDS
    _wav(tmp_path / "v.wav", np.concatenate([ruido, _tone(0.8)]))
    assert h.voiced_seconds_wav(str(tmp_path / "v.wav")) > 0.6


def test_keep_segment():
    assert not h.keep_segment({"no_speech_prob": 0.9, "avg_logprob": -1.5})
    assert h.keep_segment({"no_speech_prob": 0.9, "avg_logprob": -0.2})
    assert h.keep_segment({"text": "sin campos"})


def _cfg(k):
    return {"groq_api_key": "k", "language": "es"}.get(k)


def test_groq_no_llama_a_la_api_si_no_hay_voz(tmp_path):
    from app.stt import cloud_groq
    _wav(tmp_path / "s.wav", np.random.default_rng(1).normal(0, 50, 16000))
    with patch("app.stt.cloud_groq.config.get", side_effect=_cfg), \
         patch("app.stt.cloud_groq._cloud.http_post") as post:
        text, _ = cloud_groq.transcribe_file(str(tmp_path / "s.wav"))
    assert text == ""
    post.assert_not_called()


def test_groq_descarta_gracias_inventado(tmp_path):
    from app.stt import cloud_groq
    _wav(tmp_path / "v.wav", _tone(1.0))
    resp = MagicMock()
    resp.status_code = 200
    resp.raise_for_status.return_value = None
    resp.json.return_value = {"text": "Gracias.", "duration": 1.0,
                              "segments": [{"start": 0, "end": 1, "text": "Gracias.",
                                            "no_speech_prob": 0.2, "avg_logprob": -0.4}]}
    with patch("app.stt.cloud_groq.config.get", side_effect=_cfg), \
         patch("app.stt.cloud_groq._cloud.http_post", return_value=resp):
        text, _ = cloud_groq.transcribe_file(str(tmp_path / "v.wav"))
    assert text == ""


def test_groq_filtra_segmentos_sin_habla(tmp_path):
    from app.stt import cloud_groq
    _wav(tmp_path / "v.wav", _tone(3.0))
    resp = MagicMock()
    resp.status_code = 200
    resp.raise_for_status.return_value = None
    resp.json.return_value = {"text": "hola equipo Gracias.", "duration": 3.0, "segments": [
        {"start": 0, "end": 2, "text": " hola equipo", "no_speech_prob": 0.1, "avg_logprob": -0.3},
        {"start": 2, "end": 3, "text": " Gracias.", "no_speech_prob": 0.95, "avg_logprob": -1.6},
    ]}
    with patch("app.stt.cloud_groq.config.get", side_effect=_cfg), \
         patch("app.stt.cloud_groq._cloud.http_post", return_value=resp):
        text, _ = cloud_groq.transcribe_file(str(tmp_path / "v.wav"))
    assert text == "hola equipo"
