"""Tests del retry de los gates de arranque de run.py cuando el proceso lo
lanzo _restart_flow_process (app/dictation.py) via FLOW_RESTART=1.

Sin este retry, el auto-restart nunca funciona en la maquina real: el
proceso hijo arranca mientras el padre viejo todavia tiene el mutex de
instancia unica y el puerto 5000 tomados (_RESTART_GRACE_SECONDS=2.0 de
gracia antes de que el padre salga), asi que el mutex/puerto-gate de main()
aborta al toque. Con FLOW_RESTART=1, ambos gates reintentan hasta 30s antes
de rendirse; sin la env var, el comportamiento es el de siempre: un solo
chequeo, abort inmediato.

No se prueba run.py:main() directamente (no esta cubierto por tests: tiene
efectos secundarios pesados - arranca servidores, threads, etc. Ver
MEMORY.md "run.py no cubierto por tests"). En cambio se prueba el helper
_gate_with_restart_retry() que main() usa para AMBOS gates (mutex y puerto),
lo que ejercita la misma logica sin los efectos secundarios.
"""
import sys
import uuid

import pytest

import run


def test_retry_until_retries_and_succeeds():
    calls = []

    def check():
        calls.append(1)
        return len(calls) >= 3

    assert run._retry_until(check, timeout=1.0, interval=0.01) is True
    assert calls == [1, 1, 1]


def test_retry_until_gives_up_after_timeout():
    calls = []

    def check():
        calls.append(1)
        return False

    assert run._retry_until(check, timeout=0.03, interval=0.01) is False
    assert len(calls) >= 2


def test_gate_returns_true_immediately_if_check_passes(monkeypatch):
    monkeypatch.delenv("FLOW_RESTART", raising=False)
    calls = []

    def check():
        calls.append(1)
        return True

    assert run._gate_with_restart_retry(check) is True
    assert len(calls) == 1  # ni siquiera mira la env var


def test_gate_aborts_immediately_without_flow_restart_env(monkeypatch):
    """Comportamiento default (sin la env var): abort inmediato, sin loop -
    no debe cambiar respecto al codigo pre-fix."""
    monkeypatch.delenv("FLOW_RESTART", raising=False)
    calls = []

    def check():
        calls.append(1)
        return False

    assert run._gate_with_restart_retry(check) is False
    assert len(calls) == 1  # un solo intento, nada de retry


def test_gate_retries_when_flow_restart_set_and_eventually_succeeds(monkeypatch):
    """El caso real del auto-restart: el gate falla las primeras N veces
    (padre viejo todavia tiene el mutex/puerto) y despues pasa (el padre ya
    salio) - main() no debe abortar."""
    monkeypatch.setenv("FLOW_RESTART", "1")
    monkeypatch.setattr(run, "_retry_until", lambda check, **kw: check() or True)
    calls = []

    def check():
        calls.append(1)
        return len(calls) >= 1  # ya fallo una vez arriba en _gate_with_restart_retry

    assert run._gate_with_restart_retry(check) is True


def test_gate_gives_up_after_timeout_even_with_flow_restart_set(monkeypatch):
    monkeypatch.setenv("FLOW_RESTART", "1")
    monkeypatch.setattr(run, "_retry_until", lambda check, **kw: False)
    assert run._gate_with_restart_retry(lambda: False) is False


def test_gate_uses_retry_until_when_flow_restart_set(monkeypatch):
    """Confirma que, con la env var puesta, el gate delega en _retry_until en
    vez de rendirse tras el primer fallo."""
    monkeypatch.setenv("FLOW_RESTART", "1")
    delegated = []
    monkeypatch.setattr(
        run, "_retry_until", lambda check: delegated.append(check) or True
    )
    assert run._gate_with_restart_retry(lambda: False) is True
    assert len(delegated) == 1


@pytest.mark.skipif(sys.platform != "win32", reason="mutex de instancia unica es solo Windows")
def test_single_instance_lock_loser_does_not_leak_a_handle(monkeypatch):
    """Critical A (task-12c-fixes.md): antes del fix, una llamada perdedora
    (mutex ya existe) se quedaba con SU PROPIO handle abierto al objeto sin
    cerrarlo nunca. Eso mantenia el objeto vivo en el kernel aunque el
    "dueno" (la llamada ganadora) soltara el suyo, condenando el retry de
    FLOW_RESTART a fallar los 30s completos siempre.

    Usa un nombre de mutex descartable (Local, no Global) inyectado via el
    parametro `mutex_name` en vez del nombre real de Plainspoken, para no tocar el
    mutex global real que un Plainspoken ya corriendo en esta maquina pueda tener
    tomado ahora mismo.
    """
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    mutex_name = f"Local\\FlowTestMutex_{uuid.uuid4().hex}"
    monkeypatch.setattr(run, "_instance_mutex_handle", None)

    try:
        # First call wins the lock.
        assert run._acquire_single_instance_lock(mutex_name) is True
        winner_handle = run._instance_mutex_handle
        assert winner_handle

        # Second call loses - the mutex already exists.
        assert run._acquire_single_instance_lock(mutex_name) is False
        # The fix only ever assigns the module global on the SUCCESS path,
        # so the loser must not have clobbered it with its own (about to be
        # closed) handle.
        assert run._instance_mutex_handle == winner_handle

        # Simulate the winning "process" dying: release its handle. Windows
        # only destroys the named mutex object once every open handle to it
        # (in any process) is closed - if the loser above had leaked its
        # own handle, the object would still be alive here.
        assert kernel32.CloseHandle(winner_handle)
        monkeypatch.setattr(run, "_instance_mutex_handle", None)

        # A third call must now be able to win the lock. Before the fix this
        # would still return False forever, because the second (losing)
        # call's leaked handle kept the object alive.
        assert run._acquire_single_instance_lock(mutex_name) is True
        assert run._instance_mutex_handle
    finally:
        if run._instance_mutex_handle:
            kernel32.CloseHandle(run._instance_mutex_handle)
        monkeypatch.setattr(run, "_instance_mutex_handle", None)
