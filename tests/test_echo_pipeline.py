"""Anti-eco de reuniones: alineacion por tramos, AEC3, supresion de resto,
eco textual, limpieza de transcripts viejos, diarizacion y pipeline final."""

import numpy as np
import pytest

from app import diarization, echo_cancel, meeting_merge, meeting_pipeline

SR = 16000


def _speechy(seconds, seed=0, amp=4000):
    """Senal tipo voz: ruido modulado por silabas (envolvente 4 Hz) con pausas."""
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    t = np.arange(n) / SR
    env = (np.sin(2 * np.pi * 3.7 * t) > 0.1).astype(np.float32)
    env *= (np.sin(2 * np.pi * 0.21 * t + seed) > -0.3)
    return (rng.standard_normal(n) * amp * env).astype(np.int16)


def _delay(x, ms):
    k = int(SR * ms / 1000)
    if k >= 0:
        return np.concatenate([np.zeros(k, np.int16), x[: len(x) - k]])
    return np.concatenate([x[-k:], np.zeros(-k, np.int16)])


# --- alineacion ------------------------------------------------------------
def test_estima_lag_que_cambia_dentro_de_la_reunion():
    other = _speechy(120, seed=1)
    echo = np.concatenate([_delay(other[:60 * SR], 280), _delay(other[60 * SR:], -500)])
    mic = (echo * 0.5).astype(np.int16)
    track = echo_cancel.estimate_lag_track(mic, other, SR)
    lags = [round(lg / SR * 1000) for _, lg in track]
    assert any(abs(l - 280) <= 20 for l in lags)
    assert any(abs(l + 500) <= 20 for l in lags)


def test_sin_voz_del_otro_lag_cero():
    assert echo_cancel.estimate_lag_track(_speechy(40), np.zeros(40 * SR, np.int16), SR) == [(0, 0)]
    assert echo_cancel.estimate_single_lag(_speechy(20), np.zeros(20 * SR, np.int16), SR) is None


def test_align_reference_corre_el_sistema():
    sysc = np.arange(1000, dtype=np.int16)
    ref = echo_cancel.align_reference(sysc, [(0, 10)], 1000)
    assert ref[10] == 0 and ref[20] == 10  # ref[t] = sys[t - 10]


# --- AEC3 + resto ----------------------------------------------------------
@pytest.mark.skipif(not echo_cancel.aec_available(), reason="livekit no instalado")
def test_clean_mic_baja_el_eco_y_conserva_la_voz_propia():
    other = _speechy(30, seed=2)
    me = _speechy(30, seed=7)
    me[: 15 * SR] = 0                      # 0-15 s solo habla el otro
    other[15 * SR:] = 0                    # 15-30 s solo hablo yo
    mic = (_delay(other, 120) * 0.5 + me).astype(np.int16)
    cleaned, info = echo_cancel.clean_mic(mic, other, SR)
    assert info["method"].startswith("aec3")
    e_echo_before = np.mean(mic[5 * SR:15 * SR].astype(float) ** 2)
    e_echo_after = np.mean(cleaned[5 * SR:15 * SR].astype(float) ** 2)
    assert e_echo_after < e_echo_before * 0.05          # >13 dB menos eco
    e_me_before = np.mean(mic[16 * SR:].astype(float) ** 2)
    e_me_after = np.mean(cleaned[16 * SR:].astype(float) ** 2)
    assert e_me_after > e_me_before * 0.5               # mi voz sigue


def test_suppress_residual_respeta_la_doble_habla():
    ref = _speechy(10, seed=3)
    mic = (ref * 0.5).astype(np.int16)
    out = mic.copy()
    out[: 5 * SR] = (ref[: 5 * SR] * 0.1).astype(np.int16)          # resto de eco
    me = _speechy(5, seed=9, amp=9000)
    out[5 * SR:] = me                                              # yo hablando encima
    res, info = echo_cancel.suppress_residual(out, mic, ref)
    assert np.mean(res[: 5 * SR].astype(float) ** 2) < np.mean(out[: 5 * SR].astype(float) ** 2) * 0.3
    assert np.mean(res[5 * SR:].astype(float) ** 2) > np.mean(out[5 * SR:].astype(float) ** 2) * 0.7


def test_live_canceller_no_lanza_y_mantiene_largo():
    c = echo_cancel.LiveEchoCanceller(SR)
    other = _speechy(40, seed=4)
    mic = (_delay(other, 200) * 0.5).astype(np.int16)
    for i in range(0, 40 * SR, 20 * SR):
        out = c.process(mic[i:i + 20 * SR], other[i:i + 20 * SR])
        assert len(out) == 20 * SR
    assert abs(c.lag / SR * 1000 - 200) <= 20


# --- eco textual -------------------------------------------------------------
def test_is_echo_contenido_y_no_al_reves():
    assert meeting_merge.is_echo("Lo que pasa es que Carta funciona como",
                                 "Lo que pasa es que Carta funciona como el intermediario.")
    # el mic dice MAS que el otro: no se borra (perderia lo propio)
    assert not meeting_merge.is_echo(
        "Lo que pasa es que Carta funciona como intermediario y yo creo que deberiamos cambiarlo ya mismo",
        "Carta funciona como")
    assert not meeting_merge.is_echo("vamos con el deck manana", "hablemos del presupuesto")


def test_build_transcript_quita_eco_y_etiqueta_voces():
    mic = [{"start": 0.5, "end": 2, "text": "quien es el fresa aqui"},
           {"start": 10, "end": 12, "text": "yo creo que si, mandalo"}]
    sysg = [{"start": 0, "end": 2.2, "text": "¿Quién es el fresa aquí?"},
            {"start": 5, "end": 7, "text": "hola soy Ana"}]
    turns = [(0, 3, 0), (4, 8, 1)]
    text, info = meeting_merge.build_transcript(mic, sysg, "Ana", "Gus", turns)
    assert info["echo_segments_removed"] == 1
    assert "[Gus (voz A)] ¿Quién es el fresa aquí?" in text
    assert "[Gus (voz B)] hola soy Ana" in text
    assert "[Ana] yo creo que si, mandalo" in text
    assert "fresa aqui" not in text.split("[Ana]")[-1]


def test_clean_legacy_transcript_quita_eco_y_alucinaciones():
    t = ("[Gus] Lo que pasa es que Carta funciona como el intermediario para hacer todo.\n"
         "[Ana] Lo que pasa es que Carta funciona como. Y yo creo que hay que pagar ya.\n"
         "[Gus] Gracias por ver el video.\n"
         "[Ana] Perfecto.")
    out, st = meeting_merge.clean_legacy_transcript(t, "Ana")
    assert st["echo_lines_removed"] == 1 and st["hallucination_lines_removed"] == 1
    assert "Y yo creo que hay que pagar ya." in out
    assert "Gracias por ver el video" not in out
    assert out.count("[Ana]") == 1  # se re-unieron las lineas propias


# --- diarizacion ---------------------------------------------------------------
def test_speaker_for_y_label():
    turns = [(0, 5, 0), (5, 9, 1)]
    assert diarization.speaker_for(1, 3, turns) == 0
    assert diarization.speaker_for(5.5, 8, turns) == 1
    assert diarization.label("Gus", 1, 2) == "Gus (voz B)"
    assert diarization.label("Gus", 0, 1) == "Gus"


def test_diarize_no_corre_con_poco_audio():
    assert diarization.diarize(np.zeros(SR, np.int16), SR) == []


# --- pipeline -------------------------------------------------------------------
def test_pipeline_arma_transcript_con_stt_falso(monkeypatch):
    monkeypatch.setattr(diarization, "enabled", lambda: False)
    calls = []

    def fake_mono(path):
        calls.append(path)
        if len(calls) == 1:  # mic
            return [{"start": 1, "end": 2, "text": " Gracias.", "no_speech_prob": 0.1, "avg_logprob": -0.2},
                    {"start": 3, "end": 5, "text": " hablemos del deck"}], 10.0
        return [{"start": 0, "end": 1, "text": " Hola Ana"}], 10.0

    mic = _speechy(10, seed=5)
    sysc = np.zeros(10 * SR, np.int16)
    text, dur, info = meeting_pipeline.transcribe_stereo_samples(mic, sysc, SR, fake_mono, "Ana", "Gus")
    assert dur == 10.0
    assert text == "[Gus] Hola Ana\n[Ana] hablemos del deck"


# --- hallazgos de la revision del 18-oct -------------------------------------
def test_acuses_cortos_del_usuario_no_se_borran():
    assert not meeting_merge.is_echo("No sé.", "yo no sé si eso funciona la verdad")
    assert not meeting_merge.is_echo("Sí, claro", "sí claro que sí")
    assert not meeting_merge.is_echo("esto estaba en el chat", "esto estaba en el chat", min_words=6)


def test_live_canceller_lag_negativo_retiene_y_entrega_todo():
    c = echo_cancel.LiveEchoCanceller(SR)
    other = _speechy(60, seed=11)
    mic = (_delay(other, -500) * 0.5).astype(np.int16)  # eco ANTES que el loopback
    outs = [c.process(mic[i:i + 20 * SR], other[i:i + 20 * SR]) for i in range(0, 60 * SR, 20 * SR)]
    outs.append(c.flush())
    total = sum(len(o) for o in outs)
    assert total == len(mic)                     # no se pierde ni duplica audio
    assert abs(c.lag / SR * 1000 + 500) <= 20
    assert len(outs[1]) < 20 * SR + SR           # el chunk sale, con la cola retenida


def test_salto_de_lag_se_ubica_cerca_del_cambio_real():
    other = _speechy(240, seed=13)
    jump = 120 * SR
    echo = np.concatenate([_delay(other[:jump], 280), _delay(other[jump:], -500)])
    track = echo_cancel.estimate_lag_track((echo * 0.5).astype(np.int16), other, SR)
    starts = [st for st, lg in track if abs(lg / SR * 1000 + 500) <= 20]
    assert starts, track
    assert abs(starts[0] / SR - 120) <= 6         # antes: hasta 15 s de error


def test_cleanup_ok_respeta_dictados_que_empiezan_con_claro():
    from app import dictation
    assert dictation._cleanup_output_ok("claro me parece bien hagamoslo el lunes",
                                        "Claro, me parece bien, hagámoslo el lunes.")
    assert dictation._cleanup_output_ok("lista de compras", "- Leche\n- Pan\n- Huevos y mucho mas texto largo",
                                        prompt_name="cleanup_email")


def test_strip_filler_no_toca_vinetas_del_medio():
    from app.llm_service import strip_ai_filler
    s = "## Decisiones\n- El acta fue preparada por el notario.\n- ¿Quieres que prepare la demo? dijo Gus\n## Fin"
    assert strip_ai_filler(s) == s
