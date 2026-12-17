"""Regresion: audios grandes NO-WAV (mp3/m4a del celular) fallaban al trocear.

Bug real (reunion 125, 2026-09-07): un mp3 de 176 MB en OneDrive entraba al
camino de troceo (>18 MB) que abria el archivo con wave.open(), que solo lee
WAV/RIFF. Reventaba con 'file does not start with RIFF id' y la reunion quedaba
en status=error, sin transcript ni minuta ni brain.

Fix: antes de trocear un archivo grande que no es WAV, transcodearlo a WAV
16kHz mono con ffmpeg (via pydub) y trocear ese.
"""
import os
import wave
from pathlib import Path

import pytest

from app.stt import cloud_groq


def _make_mp3(path, seconds=1):
    pydub = pytest.importorskip("pydub")
    from pydub.generators import Sine
    seg = Sine(440).to_audio_segment(duration=seconds * 1000)
    seg.export(str(path), format="mp3")


def _write_wav(path, channels, rate, frames):
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(bytes(2 * channels * frames))


def test_transcode_to_wav_convierte_mp3(tmp_path):
    mp3 = tmp_path / "nota.mp3"
    _make_mp3(mp3, seconds=1)
    wav_path = cloud_groq._transcode_to_wav(str(mp3))
    try:
        with wave.open(wav_path, "rb") as wf:
            assert wf.getnchannels() == 1
            assert wf.getframerate() == 16000
            assert wf.getnframes() > 0
    finally:
        os.unlink(wav_path)


def test_ensure_wav_para_wav_devuelve_el_mismo(tmp_path):
    wav = tmp_path / "grab.wav"
    _write_wav(wav, channels=1, rate=16000, frames=16000)
    same, is_temp = cloud_groq._ensure_wav_for_chunking(str(wav))
    assert same == str(wav)
    assert is_temp is False


def test_ensure_wav_para_mp3_transcodea(tmp_path):
    mp3 = tmp_path / "nota.mp3"
    _make_mp3(mp3, seconds=1)
    out, is_temp = cloud_groq._ensure_wav_for_chunking(str(mp3))
    try:
        assert is_temp is True
        with wave.open(out, "rb") as wf:
            assert wf.getframerate() == 16000
    finally:
        if is_temp:
            os.unlink(out)


def test_chunk_frames_respeta_formato_real_no_asume_16k_mono(tmp_path, monkeypatch):
    """Regresion: chunk_frames era `framerate * 600` asumiendo 16kHz mono 16-bit.

    Con un WAV estereo a 44.1kHz esa cuenta pide 4x mas bytes de los previstos
    y cada chunk vuelve a superar el limite de Groq, o sea el mismo 413 que el
    troceo existe para evitar. Se baja MAX_CHUNK_BYTES para no tener que crear
    un WAV de 100 MB en el test.
    """
    limite = 1024 * 1024  # 1 MB
    monkeypatch.setattr(cloud_groq, "MAX_CHUNK_BYTES", limite)

    wav = tmp_path / "estereo441.wav"
    _write_wav(wav, channels=2, rate=44100, frames=44100 * 30)  # ~5.3 MB

    enviados = []

    def fake_post(path, language):
        enviados.append(Path(path).stat().st_size)
        return {"text": "x", "duration": 1.0, "segments": []}

    monkeypatch.setattr(cloud_groq, "_post_single_chunk", fake_post)
    cloud_groq._chunk_wav_and_transcribe(str(wav), None)

    assert len(enviados) > 1, "deberia haber partido el archivo en varios chunks"
    for size in enviados:
        assert size <= limite * 1.05, (
            f"chunk de {size / 1024 / 1024:.2f} MB supera el limite de "
            f"{limite / 1024 / 1024:.0f} MB, o sea 413 Payload Too Large"
        )
