"""Compuerta anti-eco: el mic no debe repetir la voz de la otra parte."""

import time

import numpy as np

from app import bleed_gate

SR = 16000


def _tone(seconds: float, amp: int = 3000) -> np.ndarray:
    t = np.arange(int(seconds * SR)) / SR
    return (np.sin(2 * np.pi * 220 * t) * amp).astype(np.int16)


def test_silencia_mic_donde_el_sistema_habla():
    # 0-1s solo habla el usuario; 1-2s habla la otra parte (y el mic la capta).
    mic = np.concatenate([_tone(1.0), _tone(1.0, amp=800)])
    system = np.concatenate([np.zeros(SR, dtype=np.int16), _tone(1.0)])

    out = bleed_gate.gate_mic(mic, system, SR)

    assert np.array_equal(out[: int(0.9 * SR)], mic[: int(0.9 * SR)])  # usuario intacto
    assert not out[SR + 100: 2 * SR].any()                              # eco silenciado


def test_hangover_cubre_el_retardo_del_parlante():
    system = np.concatenate([_tone(0.5), np.zeros(SR, dtype=np.int16)])
    mic = _tone(1.5, amp=800)

    out = bleed_gate.gate_mic(mic, system, SR)

    # 200ms despues de que el sistema calla sigue silenciado (eco de la sala)...
    assert not out[int(0.5 * SR): int(0.7 * SR)].any()
    # ...y pasado el hangover vuelve el mic.
    assert out[int(1.0 * SR):].any()


def test_sistema_mudo_no_toca_el_mic():
    mic = _tone(1.0)
    out = bleed_gate.gate_mic(mic, np.zeros(SR, dtype=np.int16), SR)
    assert np.array_equal(out, mic)


def test_largos_distintos_y_vacios_no_rompen():
    mic = _tone(1.0)
    assert np.array_equal(bleed_gate.gate_mic(mic, np.zeros(0, dtype=np.int16), SR), mic)
    out = bleed_gate.gate_mic(mic, _tone(0.5), SR)
    assert len(out) == len(mic)
    assert out[int(0.9 * SR):].any()  # fuera del tramo comun pasa intacto


def test_live_compuerta_el_chunk_del_mic(monkeypatch):
    """En vivo, el chunk del mic que solo trae el eco de la otra parte no se
    transcribe como si lo hubiera dicho el usuario."""
    from app import live_transcript as live

    monkeypatch.setattr(live, "DRAIN_TICK", 0.02)
    monkeypatch.setattr(live, "CHUNK_SECONDS", 0.5)
    monkeypatch.setattr(live, "MIN_FLUSH_SECONDS", 10.0)  # sin flush final
    monkeypatch.setattr(bleed_gate, "enabled", lambda: True)

    eco = _tone(0.5, amp=800)       # lo que el mic capta por el parlante
    otra_parte = _tone(0.5)         # lo mismo, limpio, por loopback
    queue = [{"mic": eco, "system": otra_parte}]
    monkeypatch.setattr(live.recorder, "drain_live",
                        lambda: {"generation": 7, "sample_rate": SR,
                                 **(queue.pop(0) if queue else {"mic": None, "system": None})})
    monkeypatch.setattr(live.recorder, "generation", lambda: 7)
    monkeypatch.setattr(live.recorder, "is_recording", lambda: True)
    monkeypatch.setattr(live.recorder, "set_live_tap", lambda enabled: None)

    transcribed = []
    monkeypatch.setattr(live.whisper_service, "transcribe_array",
                        lambda samples, **kw: transcribed.append(len(samples)) or "hola")

    live.start(9, mic_label="Yo", system_label="Pepe")
    time.sleep(0.4)
    live.stop(timeout=5)

    speakers = [s["speaker"] for s in live.get_segments(9)]
    assert speakers == ["Pepe"]
