"""Watchdog del listener de teclado.

El fallo que esto cubre, verificado en la maquina de desarrollo el 2026-08-15:
a las 03:03 un reinicio de Windows Update hizo que pythonw.exe vetara el
apagado (evento 10001 de Winsrv), el sistema entro y salio de suspension en 6
segundos, y desde ese momento el hook de teclado dejo de entregar eventos SIN
ninguna excepcion ni cambio en `listener.running`. El log de Plainspoken no registro
un solo dictado mas hasta que el proceso se reinicio 41 minutos despues.

El watchdog tiene que atrapar exactamente eso: hook sordo, todo "sano" a la
vista, y recuperarlo solo.
"""

import time
from unittest.mock import MagicMock, patch

import pytest

import config


@pytest.fixture
def dictation():
    from app import dictation as d

    d._listener = None
    d._listener_verified = None
    d._listener_verified_at = 0.0
    d._watchdog_last_check_at = 0.0
    d._watchdog_recoveries = 0
    d._last_key_event_ts = 0.0
    d.recording = False
    d.hands_free_active = False
    d.brain_note_active = False
    d.private_active = False
    d._mode_flag_set_at = 0.0
    d.stream = None
    d._record_started_at = 0.0
    d._swaps_this_recording = 0
    yield d
    d._listener = None
    d._watchdog_recoveries = 0
    d._last_key_event_ts = 0.0
    d._mode_flag_set_at = 0.0


def _alive_listener():
    lis = MagicMock()
    lis.running = True
    return lis


# ---------------------------------------------------------------------------
# El caso central: hook sordo
# ---------------------------------------------------------------------------
def test_recupera_cuando_el_hook_dejo_de_recibir_eventos(dictation):
    """listener.running sigue en True pero la tecla de prueba no llega:
    es el fallo real del 15-ago. Tiene que recrear el dictado solo."""
    dictation._listener = _alive_listener()

    with patch.object(dictation, "_verify_listener", return_value=False), \
         patch.object(dictation, "reset_dictation") as reset:
        result = dictation._watchdog_tick()

    assert result == "recovered"
    reset.assert_called_once()
    assert dictation._watchdog_recoveries == 1


def test_no_toca_nada_cuando_el_hook_responde(dictation):
    dictation._listener = _alive_listener()

    with patch.object(dictation, "_verify_listener", return_value=True), \
         patch.object(dictation, "reset_dictation") as reset:
        result = dictation._watchdog_tick()

    assert result == "ok"
    reset.assert_not_called()
    assert dictation._watchdog_recoveries == 0
    # Una verificacion exitosa del watchdog tambien cuenta para el panel.
    assert dictation._listener_verified is True


def test_recupera_si_el_listener_ni_siquiera_esta_vivo(dictation):
    dictation._listener = None

    with patch.object(dictation, "reset_dictation") as reset:
        result = dictation._watchdog_tick()

    assert result == "recovered"
    reset.assert_called_once()


# ---------------------------------------------------------------------------
# Cuando NO debe inyectar la tecla de prueba
# ---------------------------------------------------------------------------
def test_no_inyecta_durante_una_grabacion(dictation):
    """Inyectar F24 mientras el usuario mantiene el combo puede romperlo, y si
    esta grabando el hook obviamente funciona."""
    dictation._listener = _alive_listener()
    dictation.recording = True

    with patch.object(dictation, "_verify_listener") as verify, \
         patch.object(dictation, "reset_dictation") as reset:
        result = dictation._watchdog_tick()

    assert result == "skipped_recording"
    verify.assert_not_called()
    reset.assert_not_called()


@pytest.mark.parametrize("flag", ["hands_free_active", "brain_note_active", "private_active"])
def test_no_inyecta_en_los_otros_modos_de_grabacion(dictation, flag):
    """Grabacion GENUINA y recien empezada (I2): _mode_flag_set_at reciente le
    dice a _check_dictation_state_sane (que ahora corre primero, ver I2) que
    esto no es un huerfano, asi que no lo toca y el early-return de abajo
    sigue protegiendo el combo en curso como siempre."""
    dictation._listener = _alive_listener()
    setattr(dictation, flag, True)
    dictation._mode_flag_set_at = time.time()

    with patch.object(dictation, "_verify_listener") as verify:
        assert dictation._watchdog_tick() == "skipped_recording"
    verify.assert_not_called()
    assert getattr(dictation, flag) is True  # el repair no lo apago


@pytest.mark.parametrize("flag", ["hands_free_active", "brain_note_active", "private_active"])
def test_repara_mode_flag_huerfano_en_vez_de_saltear_el_tick(dictation, flag):
    """I2: el caso que este reorder existe para arreglar. start_recording
    aborto temprano (mic no disponible) y dejo el flag pegado en True sin que
    haya ninguna grabacion real en curso - _mode_flag_set_at viejo (>10s) es
    la unica pista. Antes del fix, el early-return de "hay una grabacion en
    curso" salia primero y este huerfano quedaba pegado para siempre, tapando
    ademas el resto del watchdog (nunca se detectaba un hook caido)."""
    dictation._listener = _alive_listener()
    setattr(dictation, flag, True)
    dictation._mode_flag_set_at = time.time() - 30  # se prendio hace rato

    with patch.object(dictation, "_verify_listener") as verify, \
         patch.object(dictation, "reset_dictation") as reset:
        result = dictation._watchdog_tick()

    assert result == "state_fixed"
    assert getattr(dictation, flag) is False  # el huerfano se arreglo
    verify.assert_not_called()
    reset.assert_not_called()


def test_no_inyecta_si_el_usuario_acaba_de_teclear(dictation):
    """Si hubo eventos hace poco, el hook esta vivo por definicion. Esto deja
    la inyeccion solo para ratos de inactividad, que es cuando ocurre la falla
    y cuando molestar al usuario es imposible."""
    dictation._listener = _alive_listener()
    dictation._last_key_event_ts = time.time()  # justo ahora
    dictation._listener_verified_at = time.time()  # verificado hace nada: sin sonda forzada

    with patch.object(dictation, "_verify_listener") as verify, \
         patch.object(dictation, "reset_dictation") as reset:
        result = dictation._watchdog_tick()

    assert result == "skipped_recent_activity"
    verify.assert_not_called()
    reset.assert_not_called()


def test_si_inyecta_cuando_la_actividad_es_vieja(dictation):
    dictation._listener = _alive_listener()
    dictation._last_key_event_ts = time.time() - (dictation.WATCHDOG_RECENT_KEY_WINDOW + 10)

    with patch.object(dictation, "_verify_listener", return_value=True) as verify:
        assert dictation._watchdog_tick() == "ok"
    verify.assert_called_once()


# ---------------------------------------------------------------------------
# Robustez
# ---------------------------------------------------------------------------
def test_el_tick_registra_cuando_corrio(dictation):
    dictation._listener = _alive_listener()
    dictation.recording = True

    assert dictation._watchdog_last_check_at == 0.0
    dictation._watchdog_tick()
    assert dictation._watchdog_last_check_at > 0


def test_cuenta_recuperaciones_acumuladas(dictation):
    dictation._listener = _alive_listener()

    with patch.object(dictation, "_verify_listener", return_value=False), \
         patch.object(dictation, "reset_dictation"):
        dictation._watchdog_tick()
        dictation._watchdog_tick()

    assert dictation._watchdog_recoveries == 2


def test_status_expone_el_estado_del_watchdog(dictation):
    dictation._listener = _alive_listener()

    status = dictation.dictation_status()

    assert status["watchdog_enabled"] is True
    assert status["watchdog_recoveries"] == 0
    assert status["watchdog_last_check_seconds_ago"] is None


def test_reset_dictation_acepta_un_motivo(dictation):
    """El log tiene que distinguir un reset del watchdog de uno que pidio
    el usuario desde Settings."""
    fake = _alive_listener()

    with patch.object(dictation, "_make_listener", return_value=fake), \
         patch.object(dictation, "_verify_listener", return_value=True), \
         patch("app.whisper_service.ensure_model_async", return_value=True), \
         patch.object(dictation, "_prepare_stream"):
        dictation.reset_dictation(reason="el watchdog (hook sordo)")

    assert dictation._listener is fake


def test_watchdog_se_puede_apagar_por_config(dictation, monkeypatch):
    """El thread respeta el flag; el tick en si no lo mira (lo filtra el loop),
    asi que se verifica que el default viene encendido y que el flag existe."""
    assert config.get("dictation_watchdog_enabled") is True
    monkeypatch.setattr(config, "_cache", {**config.get_all(), "dictation_watchdog_enabled": False})
    assert config.get("dictation_watchdog_enabled") is False
