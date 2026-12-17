"""
Plainspoken - Ventanas nativas de la app de escritorio (pywebview).

Plainspoken ya corre dentro de una ventana pywebview creada en run.py. Este modulo
permite abrir la ventana de notas de reunion como OTRA ventana nativa de la
misma app, en vez de dejar que el `window.open` del frontend se escape al
navegador default.

Reglas que vienen de bugs reales:

- Una sola ventana de notas para todas las reuniones: al abrir otra reunion se
  hace `load_url()` sobre la misma. Asi nunca hay que destruirla, y eso importa
  porque destruir una ventana de WebView2 con la app viva es justamente el
  camino que borra el user data folder y tumba a Plainspoken (ver on_closing en
  run.py). Al cerrarla, se oculta y queda lista para reusarse.
- Nada de esto puede lanzar hacia afuera: si pywebview no esta disponible
  (modo headless, o Plainspoken abierto desde el navegador o desde el celular via
  Tailscale), `open_meeting_window()` devuelve False y el frontend cae solo a
  `window.open`.
"""

import threading

# La GUI solo existe si run.py llego a arrancar pywebview. Hasta entonces
# (y siempre, en modo headless) cualquier intento debe fallar limpio.
_gui_running = False
_window = None
_lock = threading.Lock()

WINDOW_TITLE = "Notas de la reunion - Plainspoken"


def mark_gui_running(running: bool = True):
    """La llama run.py justo antes de webview.start()."""
    global _gui_running
    _gui_running = running


def is_available() -> bool:
    """True si se puede abrir una ventana nativa en este proceso."""
    if not _gui_running:
        return False
    try:
        import webview  # noqa: F401
    except Exception:
        return False
    return True


def _window_alive(webview, window) -> bool:
    """La ventana sigue viva si pywebview la tiene en su registro."""
    try:
        return window is not None and window in webview.windows
    except Exception:
        return False


def open_meeting_window(meeting_id: int, port: int) -> bool:
    """Abre (o reusa) la ventana nativa de notas apuntando a `meeting_id`.
    Devuelve False si no hay GUI: el frontend hace fallback al navegador."""
    global _window

    if not is_available():
        return False

    url = f"http://localhost:{port}/meeting-window?id={meeting_id}"

    try:
        import webview

        with _lock:
            if _window_alive(webview, _window):
                # Reuso: navegar y traerla al frente. restore() falla si no
                # estaba minimizada en algunos backends, por eso va aparte.
                _window.load_url(url)
                _window.show()
                try:
                    _window.restore()
                except Exception:
                    pass
                print(f"[Ventana] Notas de la reunion {meeting_id} (ventana reusada)")
                return True

            _window = webview.create_window(
                WINDOW_TITLE, url,
                width=900, height=820, min_size=(520, 480),
                text_select=True, focus=True,
            )

            def _on_closing(w=_window):
                # Ocultar en vez de destruir: destruir una ventana de WebView2
                # con la app viva es lo que borra el user data folder.
                try:
                    w.hide()
                except Exception:
                    pass
                return False

            _window.events.closing += _on_closing
            print(f"[Ventana] Notas de la reunion {meeting_id} (ventana nueva)")
            return True
    except Exception as e:
        print(f"[Ventana] No se pudo abrir la ventana nativa de notas: {e}")
        return False


def close_meeting_window():
    """Oculta la ventana de notas si esta abierta. Nunca la destruye."""
    try:
        import webview
        with _lock:
            if _window_alive(webview, _window):
                _window.hide()
    except Exception:
        pass
