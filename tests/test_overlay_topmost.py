"""Regresion: el overlay dejaba de verse mientras el dictado seguia
funcionando (2026-09-16). Causa: -topmost se fijaba una sola vez en
__init__ y nunca se reafirmaba. Windows le quita ese flag a ventanas
overrideredirect en varios casos (cambio de monitor/DPI, salir de
suspension, otra app pidiendo topmost) sin que Tk se entere; lift() solo
no lo restaura porque opera dentro del grupo de stacking que Tk CREE tener,
no el z-order real de Windows.

Corre con un Tk real (hay display en la maquina de desarrollo); no se testea
en CI sin GUI. Se salta limpio si tkinter no puede crear una ventana."""
import pytest

pytest.importorskip("customtkinter")


@pytest.fixture
def overlay():
    from app import dictation as d
    try:
        ov = d.DictationOverlay()
    except Exception as e:
        pytest.skip(f"no hay display disponible para Tk: {e}")
    yield ov
    ov.root.destroy()


def _flush(overlay):
    """Los metodos publicos usan self.root.after(0, ...); sin un mainloop
    corriendo, hay que bombear el event loop a mano para que se ejecuten."""
    overlay.root.update()


def test_show_recording_reafirma_topmost(overlay, monkeypatch):
    calls = []
    monkeypatch.setattr(overlay, "_ensure_on_top", lambda: calls.append(1))
    overlay.show_recording()
    _flush(overlay)
    assert calls, "show_recording no reafirma -topmost"


def test_show_processing_reafirma_topmost(overlay, monkeypatch):
    calls = []
    monkeypatch.setattr(overlay, "_ensure_on_top", lambda: calls.append(1))
    overlay.show_processing()
    _flush(overlay)
    assert calls, "show_processing no reafirma -topmost"


def test_show_result_reafirma_topmost(overlay, monkeypatch):
    calls = []
    monkeypatch.setattr(overlay, "_ensure_on_top", lambda: calls.append(1))
    overlay.show_result("hola")
    _flush(overlay)
    assert calls, "show_result no reafirma -topmost"


def test_ensure_on_top_hace_el_toggle_false_true(overlay):
    """El truco conocido en Tkinter+Windows es alternar el valor, no
    reasignar el mismo booleano: eso es lo que fuerza un SetWindowPos
    nuevo aunque Tk crea que el atributo no cambio."""
    seen = []
    real_attributes = overlay.root.attributes

    def spy(*args):
        if args[:1] == ("-topmost",) and len(args) > 1:
            seen.append(args[1])
        return real_attributes(*args)

    overlay.root.attributes = spy
    overlay._ensure_on_top()
    assert seen == [False, True]
