"""Velocidad y fiabilidad del dictado (auditoria 15-nov-2026).

Cubre: cleanup de un solo intento + cooldown tras 429, STT del dictado con
timeouts cortos y respaldo al Whisper local, audio conservado si todo falla,
tope de duracion, modo privado solo-local, parada de grabacion fuera del hook,
teclas fantasma por vk, vocabulario que exige dos sightings, y el prompt de
Whisper con el vocabulario. Todo con red y DB simuladas."""
import threading
import time

import httpx
import numpy as np
import pytest

import config
from app import dictation as d
from app import vocabulary, whisper_service
from app.llm import cloud
from app.stt import cloud_groq


def _cfg(monkeypatch, **vals):
    monkeypatch.setattr(config, "get", lambda k, default=None: vals.get(k, default))


def _resp(status, headers=None, text="ok"):
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    return httpx.Response(status, json={"choices": [{"message": {"content": text}}]},
                          request=req, headers=headers or {})


@pytest.fixture(autouse=True)
def _clean_cooldown():
    cloud._cooldown_until.clear()
    yield
    cloud._cooldown_until.clear()


# ---------------------------------------------------------------------------
# 2. Cleanup: un solo intento, sin sleeps, cooldown tras 429
# ---------------------------------------------------------------------------
def test_cleanup_un_solo_intento_en_429_y_activa_cooldown(monkeypatch):
    _cfg(monkeypatch, groq_api_key="k", groq_llm_model="m")
    calls = []
    monkeypatch.setattr(cloud, "http_post",
                        lambda url, **kw: calls.append(kw["timeout"]) or _resp(429, {"Retry-After": "3"}))
    monkeypatch.setattr(cloud.time, "sleep", lambda s: pytest.fail("no debe dormir"))
    llm = cloud.CloudLLM("groq")
    with cloud.fast_mode(1.5):
        with pytest.raises(httpx.HTTPStatusError):
            llm.generate("hola")
    assert len(calls) == 1
    assert calls[0] == pytest.approx(2.0)
    assert 2.0 < llm.cooldown_remaining() <= 3.0
    # Durante el cooldown ni se llama a la API.
    with cloud.fast_mode(1.5):
        with pytest.raises(cloud.RateLimitCooldown):
            llm.generate("hola")
    assert len(calls) == 1


def test_cleanup_error_de_red_no_reintenta(monkeypatch):
    _cfg(monkeypatch, groq_api_key="k", groq_llm_model="m")
    calls = []

    def boom(url, **kw):
        calls.append(1)
        raise httpx.ConnectError("sin red")

    monkeypatch.setattr(cloud, "http_post", boom)
    monkeypatch.setattr(cloud.time, "sleep", lambda s: pytest.fail("no debe dormir"))
    with cloud.fast_mode(1.5):
        with pytest.raises(httpx.ConnectError):
            cloud.CloudLLM("groq").generate("hola")
    assert calls == [1]


def test_fuera_de_modo_rapido_las_reuniones_siguen_reintentando(monkeypatch):
    _cfg(monkeypatch, groq_api_key="k", groq_llm_model="m")
    seq = [_resp(429), _resp(429), _resp(200, text="minuta")]
    monkeypatch.setattr(cloud, "http_post", lambda url, **kw: seq.pop(0))
    monkeypatch.setattr(cloud.time, "sleep", lambda s: None)
    assert cloud.CloudLLM("groq").generate("x") == "minuta"


def test_cooldown_usa_headers_y_default_20s():
    assert cloud._cooldown_seconds(_resp(429, {"Retry-After": "7"})) == 7
    assert cloud._cooldown_seconds(_resp(429, {"x-ratelimit-reset-tokens": "1m59.56s"})) == pytest.approx(119.56)
    assert cloud._cooldown_seconds(_resp(429, {"x-ratelimit-reset-tokens": "850ms"})) == pytest.approx(0.85)
    assert cloud._cooldown_seconds(_resp(429)) == 20.0
    assert cloud._cooldown_seconds(_resp(429, {"Retry-After": "0"})) == 20.0


def test_cleanup_with_timeout_se_salta_en_cooldown_sin_llamar(monkeypatch):
    _cfg(monkeypatch)
    monkeypatch.setattr(d.llm_service, "cleanup_cooldown_remaining", lambda: 12.0)
    monkeypatch.setattr(d.llm_service, "cleanup_text",
                        lambda *a, **k: pytest.fail("no debe llamar al LLM"))
    t = time.time()
    assert d._cleanup_with_timeout("hola equipo como estan todos hoy", "cleanup") is None
    assert time.time() - t < 0.2


def test_cleanup_timeout_default_1_5s_y_modo_rapido(monkeypatch):
    _cfg(monkeypatch)
    seen = {}
    import contextlib

    @contextlib.contextmanager
    def fake_fast(timeout):
        seen["timeout"] = timeout
        yield

    monkeypatch.setattr(d.llm_service, "fast_cleanup", fake_fast)
    monkeypatch.setattr(d.llm_service, "cleanup_cooldown_remaining", lambda: 0.0)
    monkeypatch.setattr(d.vocabulary, "get_top_vocab", lambda n: [])
    monkeypatch.setattr(d.llm_service, "cleanup_text",
                        lambda text, vocab_context="": "Hola equipo, como estan todos hoy.")
    out = d._cleanup_with_timeout("hola equipo como estan todos hoy", "cleanup")
    assert out == "Hola equipo, como estan todos hoy."
    assert seen["timeout"] == 1.5


# ---------------------------------------------------------------------------
# 3. STT del dictado: timeouts cortos + respaldo local
# ---------------------------------------------------------------------------
def test_budget_del_dictado():
    assert cloud_groq.dictation_budget(0) == pytest.approx(8.0)
    assert cloud_groq.dictation_budget(10) == pytest.approx(9.5)


def test_post_dictation_un_reintento_en_error_de_red(monkeypatch):
    calls = []

    def fake(url, **kw):
        calls.append(kw["timeout"])
        if len(calls) == 1:
            raise httpx.ConnectError("x")
        return httpx.Response(200, json={"text": "ok"}, request=httpx.Request("POST", url))

    monkeypatch.setattr(cloud_groq._cloud, "http_post", fake)
    out = cloud_groq._post_dictation({"file": ("a.wav", b"x", "audio/wav")}, {}, "k", 8.0)
    assert out["text"] == "ok"
    assert len(calls) == 2
    assert calls[0].connect == 3.0


def test_post_dictation_429_no_se_reintenta(monkeypatch):
    calls = []

    def fake(url, **kw):
        calls.append(1)
        return httpx.Response(429, json={}, request=httpx.Request("POST", url))

    monkeypatch.setattr(cloud_groq._cloud, "http_post", fake)
    with pytest.raises(httpx.HTTPStatusError):
        cloud_groq._post_dictation({}, {}, "k", 8.0)
    assert calls == [1]


def test_post_dictation_maximo_dos_intentos(monkeypatch):
    calls = []

    def fake(url, **kw):
        calls.append(1)
        raise httpx.ReadTimeout("lento")

    monkeypatch.setattr(cloud_groq._cloud, "http_post", fake)
    with pytest.raises(httpx.ReadTimeout):
        cloud_groq._post_dictation({}, {}, "k", 8.0)
    assert len(calls) == 2


def test_groq_falla_y_el_dictado_cae_al_whisper_local(monkeypatch):
    _cfg(monkeypatch, stt_provider="groq")
    seen = {}

    def groq_boom(path, lang, dictation=False):
        seen["dictation"] = dictation
        raise httpx.ReadTimeout("lento")

    monkeypatch.setattr(cloud_groq, "transcribe_file", groq_boom)
    monkeypatch.setattr(whisper_service._local, "is_model_ready", lambda: True)
    monkeypatch.setattr(whisper_service._local, "transcribe_audio",
                        lambda path, lang=None, **kw: ("texto local", 2.0))
    with whisper_service.dictation_context() as info:
        text, dur = whisper_service.transcribe_audio("x.wav", "auto")
    assert (text, dur) == ("texto local", 2.0)
    assert seen["dictation"] is True
    assert info["path"] == "local-fallback"
    assert "ReadTimeout" in info["error"]


def test_dictado_usa_groq_si_responde(monkeypatch):
    _cfg(monkeypatch, stt_provider="groq")
    monkeypatch.setattr(cloud_groq, "transcribe_file", lambda p, l, dictation=False: ("hola", 1.0))
    with whisper_service.dictation_context() as info:
        assert whisper_service.transcribe_audio("x.wav", "auto") == ("hola", 1.0)
    assert info["path"] == "groq"


def test_sin_contexto_de_dictado_no_hay_respaldo_local(monkeypatch):
    """Reuniones/watcher: el fallo de Groq sube tal cual (sus reintentos son otros)."""
    _cfg(monkeypatch, stt_provider="groq")

    def boom(*a, **k):
        raise httpx.ReadTimeout("lento")

    monkeypatch.setattr(cloud_groq, "transcribe_file", boom)
    monkeypatch.setattr(whisper_service._local, "transcribe_audio",
                        lambda *a, **k: pytest.fail("no debe usar el local"))
    with pytest.raises(httpx.ReadTimeout):
        whisper_service.transcribe_audio("x.wav", "auto")


def test_sin_modelo_local_listo_el_error_sube_y_se_pide_la_carga(monkeypatch):
    _cfg(monkeypatch, stt_provider="groq")
    kicked = []

    def boom(*a, **k):
        raise httpx.ConnectError("sin red")

    monkeypatch.setattr(cloud_groq, "transcribe_file", boom)
    monkeypatch.setattr(whisper_service._local, "is_model_ready", lambda: False)
    monkeypatch.setattr(whisper_service._local, "ensure_model_async", lambda: kicked.append(1))
    with whisper_service.dictation_context():
        with pytest.raises(httpx.ConnectError):
            whisper_service.transcribe_audio("x.wav", "auto")
    assert kicked == [1]


# ---------------------------------------------------------------------------
# 7. Groq: vocabulario como prompt
# ---------------------------------------------------------------------------
def test_groq_manda_el_vocabulario_como_prompt(monkeypatch, tmp_path):
    _cfg(monkeypatch, groq_api_key="k")
    monkeypatch.setattr(cloud_groq, "_vocab_prompt", lambda: "Acme, Zeta")
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"RIFFxxxx")
    sent = []

    def fake(url, **kw):
        sent.append(kw["data"])
        return httpx.Response(200, json={"text": "ok"}, request=httpx.Request("POST", url))

    monkeypatch.setattr(cloud_groq._cloud, "http_post", fake)
    cloud_groq._post_single_chunk(str(wav), "es")          # reuniones
    cloud_groq._post_single_chunk(str(wav), "es", budget=9.0)  # dictado
    assert [x["prompt"] for x in sent] == ["Acme, Zeta"] * 2


def test_vocab_prompt_se_trunca_en_limite_de_termino(monkeypatch):
    _cfg(monkeypatch)
    terms = ", ".join(f"Termino{i}" for i in range(200))
    monkeypatch.setattr(vocabulary, "get_hotwords", lambda max_terms=50: terms)
    p = cloud_groq._vocab_prompt()
    assert len(p) <= cloud_groq.PROMPT_MAX_CHARS
    assert not p.endswith(",") and p.split(", ")[-1].startswith("Termino")


# ---------------------------------------------------------------------------
# 4. Un dictado cuya transcripcion falla NO se pierde
# ---------------------------------------------------------------------------
class _Overlay:
    def __init__(self):
        self.msgs = []

    def show_processing(self):
        pass

    def show_result(self, m):
        self.msgs.append(m)

    def hide(self):
        self.msgs.append("hide")


def test_si_la_transcripcion_falla_se_conserva_el_wav(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "RECORDINGS_DIR", tmp_path)
    ov = _Overlay()
    monkeypatch.setattr(d, "overlay", ov)
    rows = []
    monkeypatch.setattr(d, "_save_to_inbox", lambda item: rows.append(item))
    monkeypatch.setattr(d, "_get_active_window_title", lambda: "t")

    def boom(path, lang=None):
        raise httpx.ConnectError("sin red")

    monkeypatch.setattr(d.whisper_service, "transcribe_audio", boom)
    d.process_audio(b"RIFF-audio-de-prueba")
    kept = list((tmp_path / "failed_dictations").glob("dictation-*.wav"))
    assert len(kept) == 1
    assert kept[0].read_bytes() == b"RIFF-audio-de-prueba"
    assert any("audio guardado" in m for m in ov.msgs)
    assert "hide" not in ov.msgs
    for _ in range(100):
        if rows:
            break
        time.sleep(0.01)
    assert rows and rows[0].source == "dictation_error"


# ---------------------------------------------------------------------------
# 5. Tope de duracion
# ---------------------------------------------------------------------------
def test_audio_callback_dispara_el_corte_una_sola_vez(monkeypatch):
    fired = []
    ev = threading.Event()
    monkeypatch.setattr(d, "_auto_stop_max", lambda gen: (fired.append(gen), ev.set()))
    monkeypatch.setattr(d, "recording", True)
    monkeypatch.setattr(d, "audio_frames", [])
    monkeypatch.setattr(d, "_audio_watchdog", None)
    monkeypatch.setattr(d, "_rec_samples", 0)
    monkeypatch.setattr(d, "_max_samples", 1000)
    monkeypatch.setattr(d, "_max_stop_fired", False)
    monkeypatch.setattr(d, "_record_gen", 7)
    block = np.zeros((600, 1), dtype="int16")
    d.audio_callback(block, 600, None, None)
    assert not fired
    d.audio_callback(block, 600, None, None)
    d.audio_callback(block, 600, None, None)
    assert ev.wait(1.0)
    time.sleep(0.05)
    assert fired == [7]


@pytest.mark.parametrize("flag,kind", [
    (None, "ptt"), ("hands_free_active", "hf"),
    ("brain_note_active", "bn"), ("private_active", "pv"),
])
def test_auto_stop_rutea_segun_el_modo(monkeypatch, flag, kind):
    got = []
    monkeypatch.setattr(d, "_schedule_stop", lambda k: got.append(k))
    monkeypatch.setattr(d, "recording", True)
    monkeypatch.setattr(d, "_record_gen", 3)
    monkeypatch.setattr(d, "_max_len_latch", False)
    for f in ("hands_free_active", "brain_note_active", "private_active"):
        monkeypatch.setattr(d, f, f == flag)
    d._auto_stop_max(3)
    assert got == [kind]
    assert d.hands_free_active is False and d.brain_note_active is False
    assert d.private_active is False
    assert d._max_len_latch is True  # evita reiniciar con las teclas aun apretadas


def test_auto_stop_ignora_una_grabacion_mas_nueva(monkeypatch):
    got = []
    monkeypatch.setattr(d, "_schedule_stop", lambda k: got.append(k))
    monkeypatch.setattr(d, "recording", True)
    monkeypatch.setattr(d, "_record_gen", 5)
    d._auto_stop_max(4)
    assert got == []


# ---------------------------------------------------------------------------
# 6. Modo privado: solo modelo local; no pisa una grabacion nueva
# ---------------------------------------------------------------------------
def test_privado_transcribe_solo_con_el_local(monkeypatch):
    monkeypatch.setattr(d, "overlay", None)
    local = []
    monkeypatch.setattr(d.whisper_service, "transcribe_audio_local",
                        lambda path, lang=None, private=False: local.append(private) or ("secreto", 1.0))
    monkeypatch.setattr(d.whisper_service, "transcribe_audio",
                        lambda *a, **k: pytest.fail("el modo privado no puede usar Groq"))
    pasted = []
    monkeypatch.setattr(d.paste_service, "paste_text", lambda t, **k: pasted.append(t) or "clipboard")
    monkeypatch.setattr(d, "_get_active_window_title", lambda: "t")
    d.process_audio_private(b"RIFF")
    assert local == [True]
    assert pasted == ["secreto"]


def test_privado_no_borra_los_frames_de_una_grabacion_nueva(monkeypatch):
    monkeypatch.setattr(d, "overlay", None)
    nuevos = [np.zeros((10, 1), dtype="int16")]
    monkeypatch.setattr(d, "audio_frames", nuevos)
    monkeypatch.setattr(d, "recording", True)  # ya empezo otra grabacion
    monkeypatch.setattr(d.whisper_service, "transcribe_audio_local",
                        lambda path, lang=None, private=False: ("hola", 1.0))
    monkeypatch.setattr(d.paste_service, "paste_text", lambda t, **k: "clipboard")
    monkeypatch.setattr(d, "_get_active_window_title", lambda: "t")
    d.process_audio_private(b"RIFF")
    assert d.audio_frames is nuevos and len(nuevos) == 1


# ---------------------------------------------------------------------------
# 8. El hook solo baja flags y encola; lo pesado va en un thread
# ---------------------------------------------------------------------------
def test_on_release_no_bloquea_el_hook(monkeypatch):
    from pynput import keyboard
    _cfg(monkeypatch, hotkey="ctrl+alt", hands_free_hotkey="ctrl+alt+space",
         brain_note_hotkey="ctrl+alt+n", private_hotkey="ctrl+alt+p")
    done = threading.Event()
    order = []

    def slow_stop(**k):
        order.append("stop")
        time.sleep(0.4)
        return b"audio"

    monkeypatch.setattr(d, "stop_recording", slow_stop)
    monkeypatch.setattr(d, "process_audio", lambda b: (order.append("process"), done.set()))
    monkeypatch.setattr(d.media_control, "resume_paused", lambda: None)
    monkeypatch.setattr(d, "overlay", None)
    monkeypatch.setattr(d, "keys_pressed", {keyboard.Key.ctrl_l, keyboard.Key.alt_l})
    monkeypatch.setattr(d, "recording", True)
    for f in ("hands_free_active", "brain_note_active", "private_active",
              "_hf_triggered", "_brain_triggered", "_private_triggered"):
        monkeypatch.setattr(d, f, False)
    monkeypatch.setattr(d, "_ptt_start_timer", None)

    t = time.time()
    d.on_release(keyboard.Key.alt_l)
    assert time.time() - t < 0.2          # el hook volvio rapido
    assert d.recording is False           # y el estado ya esta consistente
    assert not d._no_pending_stop.is_set()
    assert done.wait(3.0)
    assert order == ["stop", "process"]
    assert d._no_pending_stop.wait(1.0)


# ---------------------------------------------------------------------------
# 9. Teclas fantasma: se descartan por virtual-key
# ---------------------------------------------------------------------------
def test_discard_por_vk_aunque_cambie_el_char(monkeypatch):
    from pynput.keyboard import KeyCode, Key
    monkeypatch.setattr(d, "keys_pressed", {Key.ctrl_l, KeyCode(vk=0x56, char="\x16")})
    d._discard_pressed(KeyCode(vk=0x56, char="v"))
    assert d.keys_pressed == {Key.ctrl_l}
    d._discard_pressed(Key.ctrl_l)
    assert d.keys_pressed == set()


def test_discard_tolera_objetos_sin_vk(monkeypatch):
    monkeypatch.setattr(d, "keys_pressed", {"ctrl", "alt"})
    d._discard_pressed("ctrl")
    assert d.keys_pressed == {"alt"}


# ---------------------------------------------------------------------------
# 10. Vocabulario: una edicion no basta; cache de la consulta
# ---------------------------------------------------------------------------
@pytest.fixture
def vocab_db(tmp_path, monkeypatch):
    from db.models import init_db
    Session = init_db(str(tmp_path / "vocab.db"))
    monkeypatch.setattr(vocabulary, "_Session", Session)
    monkeypatch.setattr(vocabulary, "_bump_usage", lambda ids: None)
    vocabulary.invalidate_cache()
    yield Session
    vocabulary.invalidate_cache()


def _entry(Session, wrong):
    from db.models import Vocabulary
    s = Session()
    try:
        e = s.query(Vocabulary).filter(Vocabulary.wrong_text == wrong).first()
        return (e.confirmed, e.correct_text, e.times_applied) if e else None
    finally:
        s.close()


def test_una_sola_edicion_no_crea_reemplazo_global(vocab_db):
    vocabulary.learn_from_edit("hablamos con rafel ayer", "hablamos con Rafael ayer")
    assert _entry(vocab_db, "rafel") == (False, "Rafael", 1)
    assert vocabulary.apply_vocabulary("llame a rafel") == "llame a rafel"


def test_la_misma_correccion_dos_veces_se_confirma_y_se_aplica(vocab_db):
    vocabulary.learn_from_edit("hablamos con rafel ayer", "hablamos con Rafael ayer")
    vocabulary.learn_from_edit("ayer rafel llamo", "ayer Rafael llamo")
    assert _entry(vocab_db, "rafel") == (True, "Rafael", 2)
    assert vocabulary.apply_vocabulary("llame a rafel") == "llame a Rafael"


def test_otra_correccion_reinicia_el_conteo(vocab_db):
    vocabulary.learn_from_edit("hablamos con rafel ayer", "hablamos con Rafael ayer")
    vocabulary.learn_from_edit("hablamos con rafel ayer", "hablamos con Rafa ayer")
    assert _entry(vocab_db, "rafel") == (False, "Rafa", 1)


def test_misma_frase_dos_veces_en_una_edicion_cuenta_una(vocab_db):
    vocabulary.learn_from_edit("rafel dijo que rafel viene", "Rafael dijo que Rafael viene")
    assert _entry(vocab_db, "rafel") == (False, "Rafael", 1)


def test_apply_vocabulary_cachea_la_consulta(monkeypatch):
    from unittest.mock import MagicMock
    session = MagicMock()
    session.query.return_value.filter.return_value.order_by.return_value.all.return_value = []
    n = []
    monkeypatch.setattr(vocabulary, "_get_session", lambda: n.append(1) or session)
    vocabulary.invalidate_cache()
    vocabulary.apply_vocabulary("hola")
    vocabulary.apply_vocabulary("hola")
    assert len(n) == 1
    vocabulary.invalidate_cache()
    vocabulary.apply_vocabulary("hola")
    assert len(n) == 2
    vocabulary.invalidate_cache()
