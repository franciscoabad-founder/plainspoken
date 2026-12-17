"""Tests de contrato para el registry de proveedores STT (app/stt/).

Nunca pegan a una API real: toda llamada HTTP de GroqSTT va mockeada.
"""

from unittest.mock import MagicMock, patch

import numpy as np
import pytest


@pytest.fixture(autouse=True)
def _no_vocab_db(monkeypatch):
    """_vocab_prompt() leeria la DB real de vocabulario; en tests no."""
    from app.stt import cloud_groq
    monkeypatch.setattr(cloud_groq, "_vocab_prompt", lambda: "")

from app.stt import STT_REGISTRY, available_providers, get_stt_provider
from app.stt.local_whisper import LocalWhisperSTT
from app.stt.cloud_groq import GroqSTT


# ---------------------------------------------------------------------------
# Registry / factory
# ---------------------------------------------------------------------------
def test_registry_tiene_local_y_groq():
    assert STT_REGISTRY["local"] is LocalWhisperSTT
    assert STT_REGISTRY["groq"] is GroqSTT
    assert set(available_providers()) == {"local", "groq"}


def test_get_stt_provider_local():
    assert isinstance(get_stt_provider("local"), LocalWhisperSTT)


def test_get_stt_provider_groq():
    assert isinstance(get_stt_provider("groq"), GroqSTT)


def test_get_stt_provider_nombre_invalido_cae_a_local():
    assert isinstance(get_stt_provider("no-existe"), LocalWhisperSTT)
    assert isinstance(get_stt_provider(None), LocalWhisperSTT)
    assert isinstance(get_stt_provider(""), LocalWhisperSTT)


def test_get_stt_provider_cachea_instancia():
    a = get_stt_provider("groq")
    b = get_stt_provider("groq")
    assert a is b


# ---------------------------------------------------------------------------
# Cada entrada del registry cumple el Protocol (metodos presentes y llamables)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["local", "groq"])
def test_proveedor_implementa_la_interfaz_completa(name):
    provider = get_stt_provider(name)
    for method in ("transcribe_file", "transcribe_array", "transcribe_stereo",
                   "is_ready", "ensure_ready_async", "wait_until_ready", "get_state"):
        assert callable(getattr(provider, method))


# ---------------------------------------------------------------------------
# GroqSTT: sin API key
# ---------------------------------------------------------------------------
def test_groq_is_ready_false_sin_api_key():
    with patch("app.stt.cloud_groq.config.get", return_value=""):
        assert GroqSTT().is_ready() is False


def test_groq_get_state_sin_api_key_reporta_error():
    with patch("app.stt.cloud_groq.config.get", return_value=""):
        state = GroqSTT().get_state()
        assert state["ready"] is False
        assert state["error"] is not None


def test_groq_transcribe_file_sin_api_key_lanza(tmp_path):
    wav_path = tmp_path / "no_existe_de_verdad.wav"
    with patch("app.stt.cloud_groq.config.get", return_value=""):
        with pytest.raises(RuntimeError, match="API key"):
            GroqSTT().transcribe_file(str(wav_path))


# ---------------------------------------------------------------------------
# GroqSTT: con API key, llamada HTTP mockeada
# ---------------------------------------------------------------------------
def _mock_config_get(overrides):
    def _get(key):
        return overrides.get(key)
    return _get


def _make_wav(path, seconds=1.0, sample_rate=16000):
    import wave
    n_samples = int(sample_rate * seconds)
    # Tono audible: el proveedor Groq ya no llama a la API con audio mudo
    # (filtro anti-alucinaciones, app/stt/hallucination.py).
    t = np.arange(n_samples) / sample_rate
    samples = (np.sin(2 * np.pi * 220 * t) * 3000).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(samples.tobytes())


def test_groq_transcribe_file_llama_a_la_api_y_devuelve_texto(tmp_path):
    wav_path = tmp_path / "audio.wav"
    _make_wav(wav_path, seconds=1.0)

    mock_response = MagicMock()
    mock_response.raise_for_status.return_value = None
    mock_response.json.return_value = {"text": "hola mundo", "duration": 1.0}

    overrides = {"groq_api_key": "gsk_test", "groq_stt_model": None, "language": None}
    with patch("app.stt.cloud_groq.config.get", side_effect=_mock_config_get(overrides)):
        with patch("app.stt.cloud_groq._cloud.http_post", return_value=mock_response) as post:
            text, duration = GroqSTT().transcribe_file(str(wav_path))

    assert text == "hola mundo"
    assert duration == 1.0
    post.assert_called_once()
    assert post.call_args.kwargs["headers"]["Authorization"] == "Bearer gsk_test"


def test_groq_transcribe_file_audio_muy_corto_no_llama_a_la_api(tmp_path):
    wav_path = tmp_path / "corto.wav"
    _make_wav(wav_path, seconds=0.05)

    overrides = {"groq_api_key": "gsk_test", "groq_stt_model": None, "language": None}
    with patch("app.stt.cloud_groq.config.get", side_effect=_mock_config_get(overrides)):
        with patch("app.stt.cloud_groq._cloud.http_post") as post:
            text, duration = GroqSTT().transcribe_file(str(wav_path))

    assert text == ""
    post.assert_not_called()


def test_groq_transcribe_array_escribe_wav_temporal_y_transcribe():
    t = np.arange(16000) / 16000
    samples = (np.sin(2 * np.pi * 220 * t) * 3000).astype(np.int16)  # 1s audible

    mock_response = MagicMock()
    mock_response.raise_for_status.return_value = None
    mock_response.json.return_value = {"text": "listo", "duration": 1.0}

    overrides = {"groq_api_key": "gsk_test", "groq_stt_model": None, "language": None}
    with patch("app.stt.cloud_groq.config.get", side_effect=_mock_config_get(overrides)):
        with patch("app.stt.cloud_groq._cloud.http_post", return_value=mock_response):
            text = GroqSTT().transcribe_array(samples, sample_rate=16000)

    assert text == "listo"


def test_groq_transcribe_array_buffer_corto_no_llama_a_la_api():
    samples = np.zeros(10, dtype=np.int16)  # muy por debajo de MIN_AUDIO_SECONDS
    with patch("app.stt.cloud_groq._cloud.http_post") as post:
        text = GroqSTT().transcribe_array(samples, sample_rate=16000)
    assert text == ""
    post.assert_not_called()
