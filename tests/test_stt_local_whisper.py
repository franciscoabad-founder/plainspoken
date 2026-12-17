import threading
import sys
import time
import wave
from unittest.mock import patch, MagicMock

import pytest

from app.stt import local_whisper
from app.stt.local_whisper import _resolve_device, transcribe_audio, MIN_AUDIO_SECONDS


# ---------------------------------------------------------------------------
# _resolve_device
# ---------------------------------------------------------------------------
def test_resolve_device_explicit():
    def mock_get(key):
        if key == "whisper_device":
            return "cuda"
        if key == "whisper_compute_type":
            return "float32"
        return None

    with patch("app.stt.local_whisper.config.get", side_effect=mock_get):
        device, compute = _resolve_device()
        assert device == "cuda"
        assert compute == "float32"

def test_resolve_device_auto_cuda_detected():
    mock_ct2 = MagicMock()
    mock_ct2.get_supported_compute_types.return_value = {"float16", "int8"}

    mock_torch = MagicMock()
    mock_torch.cuda.is_available.return_value = True

    def mock_get(key):
        return "auto"

    with patch("app.stt.local_whisper.config.get", side_effect=mock_get):
        with patch.dict(sys.modules, {"ctranslate2": mock_ct2, "torch": mock_torch}):
            device, compute = _resolve_device()

    assert device == "cuda"
    assert compute == "float16"

def test_resolve_device_auto_cuda_not_detected():
    mock_ct2 = MagicMock()
    mock_ct2.get_supported_compute_types.return_value = []

    mock_torch = MagicMock()
    mock_torch.cuda.is_available.return_value = False

    def mock_get(key):
        return "auto"

    with patch("app.stt.local_whisper.config.get", side_effect=mock_get):
        with patch.dict(sys.modules, {"ctranslate2": mock_ct2, "torch": mock_torch}):
            device, compute = _resolve_device()

    assert device == "cpu"
    assert compute == "int8"

def test_resolve_device_auto_import_error():
    def mock_get(key):
        return "auto"

    with patch("app.stt.local_whisper.config.get", side_effect=mock_get):
        with patch.dict(sys.modules, {"ctranslate2": None, "torch": None}):
            device, compute = _resolve_device()

    assert device == "cpu"
    assert compute == "int8"

def test_resolve_device_auto_exception_during_detection():
    mock_ct2 = MagicMock()
    mock_ct2.get_supported_compute_types.side_effect = Exception("Some CT2 error")

    mock_torch = MagicMock()
    mock_torch.cuda.is_available.side_effect = Exception("Some Torch error")

    def mock_get(key):
        return "auto"

    with patch("app.stt.local_whisper.config.get", side_effect=mock_get):
        with patch.dict(sys.modules, {"ctranslate2": mock_ct2, "torch": mock_torch}):
            device, compute = _resolve_device()

    assert device == "cpu"
    assert compute == "int8"


# ---------------------------------------------------------------------------
# transcribe_audio
# ---------------------------------------------------------------------------
@pytest.fixture
def mock_get_model():
    with patch('app.stt.local_whisper.get_model') as mock:
        yield mock

@pytest.fixture
def mock_config():
    with patch('app.stt.local_whisper.config') as mock:
        mock.get.return_value = 'es'
        yield mock

@pytest.fixture
def mock_get_hotwords():
    with patch('app.stt.local_whisper._get_hotwords') as mock:
        mock.return_value = ""
        yield mock

class MockSegment:
    def __init__(self, text, no_speech_prob=0.0, avg_logprob=0.0):
        self.text = text
        self.no_speech_prob = no_speech_prob
        self.avg_logprob = avg_logprob

class MockInfo:
    def __init__(self, duration):
        self.duration = duration

def test_transcribe_audio_success(mock_get_model, mock_config, mock_get_hotwords, tmp_path):
    model = MagicMock()
    mock_get_model.return_value = model

    segments = [MockSegment("Hola mundo")]
    info = MockInfo(2.5)
    model.transcribe.return_value = (segments, info)

    # We need a valid wave file or mock wave.open to avoid triggering the exception block
    # Let's mock wave.open so it doesn't fail on "not a real wave" and doesn't trigger the except Exception block
    fake_audio = tmp_path / "fake.wav"
    fake_audio.write_bytes(b"dummy")

    with patch('wave.open') as mock_wave:
        mock_wf = MagicMock()
        mock_wf.getnframes.return_value = 16000 * 3  # 3 seconds
        mock_wf.getframerate.return_value = 16000
        mock_wave.return_value.__enter__.return_value = mock_wf

        text, duration = transcribe_audio(fake_audio)

    assert text == "Hola mundo"
    assert duration == 2.5
    model.transcribe.assert_called_once()

def test_transcribe_audio_model_error_propagation(mock_get_model, mock_config, mock_get_hotwords, tmp_path):
    model = MagicMock()
    mock_get_model.return_value = model

    model.transcribe.side_effect = RuntimeError("Model failed")

    fake_audio = tmp_path / "fake.wav"
    fake_audio.write_bytes(b"dummy")

    with patch('wave.open') as mock_wave:
        mock_wf = MagicMock()
        mock_wf.getnframes.return_value = 16000 * 3
        mock_wf.getframerate.return_value = 16000
        mock_wave.return_value.__enter__.return_value = mock_wf

        with pytest.raises(RuntimeError, match="Model failed"):
            transcribe_audio(fake_audio)

def test_transcribe_audio_below_min_seconds(mock_get_model, mock_config, tmp_path):
    fake_audio = tmp_path / "fake.wav"
    fake_audio.write_bytes(b"dummy")

    with patch('wave.open') as mock_wave:
        mock_wf = MagicMock()
        mock_wf.getnframes.return_value = 1000
        mock_wf.getframerate.return_value = 16000 # duration = 1000/16000 = 0.0625s < 0.3s
        mock_wave.return_value.__enter__.return_value = mock_wf

        text, duration = transcribe_audio(fake_audio)

        assert text == ""
        assert duration < MIN_AUDIO_SECONDS

        # Ensure model is not called
        mock_get_model.return_value.transcribe.assert_not_called()

def test_transcribe_audio_wave_error_fallback(mock_get_model, mock_config, mock_get_hotwords, tmp_path):
    # Tests that if wave.open fails, it ignores the MIN_AUDIO_SECONDS check and passes directly to whisper
    model = MagicMock()
    mock_get_model.return_value = model

    segments = [MockSegment("Fallback success")]
    info = MockInfo(2.0)
    model.transcribe.return_value = (segments, info)

    fake_audio = tmp_path / "fake.wav"
    fake_audio.write_bytes(b"dummy not wave")

    with patch('wave.open', side_effect=wave.Error("not a wave file")):
        text, duration = transcribe_audio(fake_audio)

    assert text == "Fallback success"
    assert duration == 2.0
    model.transcribe.assert_called_once()
# ---------------------------------------------------------------------------
# local_whisper: maquina de estado del modelo
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def _clean_model_state():
    """Cada test arranca sin modelo cargado y lo deja asi al terminar."""
    local_whisper._model = None
    local_whisper._model_ready = False
    local_whisper._model_loading = False
    local_whisper._load_error = None
    yield
    local_whisper._model = None
    local_whisper._model_ready = False
    local_whisper._model_loading = False
    local_whisper._load_error = None


def test_get_state_reports_idle_when_nothing_loaded():
    state = local_whisper.get_state()
    assert state["ready"] is False
    assert state["loading"] is False
    assert state["error"] is None


def test_ensure_model_async_loads_in_background_and_marks_ready():
    def fake_get_model():
        time.sleep(0.05)
        local_whisper._model = MagicMock()
        local_whisper._model_ready = True
        return local_whisper._model

    with patch.object(local_whisper, "get_model", side_effect=fake_get_model):
        started = local_whisper.ensure_model_async()
        assert started is True
        assert local_whisper.get_state()["loading"] is True
        local_whisper.wait_until_ready(timeout=5)

    assert local_whisper.is_model_ready() is True
    assert local_whisper.get_state()["loading"] is False


def test_ensure_model_async_is_idempotent_while_loading():
    release = threading.Event()

    def slow_get_model():
        release.wait(timeout=5)
        local_whisper._model = MagicMock()
        local_whisper._model_ready = True
        return local_whisper._model

    with patch.object(local_whisper, "get_model", side_effect=slow_get_model) as spy:
        assert local_whisper.ensure_model_async() is True
        # Segunda llamada mientras carga: no debe arrancar otra carga.
        assert local_whisper.ensure_model_async() is False
        release.set()
        local_whisper.wait_until_ready(timeout=5)
        assert spy.call_count == 1


def test_ensure_model_async_records_error_and_allows_retry():
    with patch.object(local_whisper, "get_model", side_effect=RuntimeError("CUDA boom")):
        local_whisper.ensure_model_async()
        deadline = time.time() + 5
        while local_whisper.get_state()["loading"] and time.time() < deadline:
            time.sleep(0.01)

    state = local_whisper.get_state()
    assert state["ready"] is False
    assert state["loading"] is False
    assert "CUDA boom" in (state["error"] or "")

    # Tras el error debe poder reintentarse (no queda trabado en "loading").
    with patch.object(local_whisper, "get_model", return_value=MagicMock()):
        assert local_whisper.ensure_model_async() is True


def test_unload_model_frees_state_so_next_use_reloads():
    local_whisper._model = MagicMock()
    local_whisper._model_ready = True

    local_whisper.unload_model()

    assert local_whisper._model is None
    assert local_whisper.is_model_ready() is False
    assert local_whisper.get_state()["loading"] is False


def test_reload_model_leaves_state_recoverable():
    """El bug original: reload_model dejaba ready=False sin forma de volver."""
    local_whisper._model = MagicMock()
    local_whisper._model_ready = True

    local_whisper.reload_model()
    assert local_whisper.is_model_ready() is False

    with patch.object(local_whisper, "get_model", return_value=MagicMock()):
        assert local_whisper.ensure_model_async() is True


