"""Tests de la ventana nativa de notas (pywebview)."""

import sys
import types

import pytest

from app import desktop_window


@pytest.fixture(autouse=True)
def reset_state():
    desktop_window.mark_gui_running(False)
    desktop_window._window = None
    yield
    desktop_window.mark_gui_running(False)
    desktop_window._window = None


class _FakeEvents:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self


class _FakeWindow:
    def __init__(self, title, url):
        self.title, self.url = title, url
        self.events = types.SimpleNamespace(closing=_FakeEvents())
        self.shown = 0
        self.hidden = 0
        self.destroyed = False

    def load_url(self, url):
        self.url = url

    def show(self):
        self.shown += 1

    def hide(self):
        self.hidden += 1

    def restore(self):
        raise RuntimeError("no estaba minimizada")  # debe tragarse

    def destroy(self):
        self.destroyed = True


@pytest.fixture
def fake_webview(monkeypatch):
    """Modulo webview de mentira, registrado en sys.modules."""
    mod = types.ModuleType("webview")
    mod.windows = []

    def create_window(title, url, **kwargs):
        w = _FakeWindow(title, url)
        mod.windows.append(w)
        return w

    mod.create_window = create_window
    monkeypatch.setitem(sys.modules, "webview", mod)
    desktop_window.mark_gui_running(True)
    return mod


def test_sin_gui_no_abre_nada(monkeypatch):
    """Plainspoken headless / abierto desde el navegador: el frontend hace fallback."""
    assert desktop_window.is_available() is False
    assert desktop_window.open_meeting_window(1, 5000) is False


def test_abre_una_ventana_con_la_url_de_la_reunion(fake_webview):
    assert desktop_window.open_meeting_window(7, 5000) is True
    assert len(fake_webview.windows) == 1
    assert fake_webview.windows[0].url == "http://localhost:5000/meeting-window?id=7"


def test_reusa_la_misma_ventana_para_otra_reunion(fake_webview):
    """Nunca se destruye una ventana de WebView2 con la app viva."""
    desktop_window.open_meeting_window(7, 5000)
    desktop_window.open_meeting_window(9, 5000)

    assert len(fake_webview.windows) == 1, "no debe crear una segunda ventana"
    w = fake_webview.windows[0]
    assert w.url.endswith("id=9")
    assert w.shown == 1       # la trajo al frente
    assert w.destroyed is False


def test_recrea_si_la_ventana_ya_no_existe(fake_webview):
    desktop_window.open_meeting_window(7, 5000)
    fake_webview.windows.clear()  # el usuario la cerro de verdad

    assert desktop_window.open_meeting_window(8, 5000) is True
    assert len(fake_webview.windows) == 1
    assert fake_webview.windows[0].url.endswith("id=8")


def test_cerrar_oculta_pero_no_destruye(fake_webview):
    desktop_window.open_meeting_window(7, 5000)
    w = fake_webview.windows[0]

    handler = w.events.closing.handlers[0]
    assert handler() is False, "debe cancelar el cierre nativo"
    assert w.hidden == 1
    assert w.destroyed is False


def test_un_error_de_pywebview_no_se_propaga(monkeypatch):
    mod = types.ModuleType("webview")
    mod.windows = []

    def boom(*a, **kw):
        raise RuntimeError("WebView2 no instalado")

    mod.create_window = boom
    monkeypatch.setitem(sys.modules, "webview", mod)
    desktop_window.mark_gui_running(True)

    assert desktop_window.open_meeting_window(1, 5000) is False


def test_close_meeting_window_es_seguro_sin_ventana():
    desktop_window.close_meeting_window()  # no debe lanzar
