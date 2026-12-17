"""Vigila que una grabacion de dictado siga recibiendo frames de audio.

PortAudio/WASAPI entrega audio llamando a un callback; si el stream se cae
(USB selective suspend, otra app en modo exclusivo, glitch de driver) el
callback simplemente deja de invocarse, sin excepcion, y el objeto stream
sigue diciendo "started". Este watchdog detecta ese silencio y dispara un
callback para que dictation.py cambie de microfono o corte limpio.
"""
from __future__ import annotations

import threading
import time
from typing import Callable


class AudioWatchdog:
    def __init__(self, stall_seconds: float = 2.5, poll_seconds: float = 1.0):
        self._stall_seconds = stall_seconds
        self._poll_seconds = poll_seconds
        self._frames = 0
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def note_frames(self, count: int) -> None:
        with self._lock:
            self._frames += int(count)

    def _snapshot(self) -> int:
        with self._lock:
            return self._frames

    def start(
        self,
        *,
        generation: int,
        is_recording: Callable[[], bool],
        current_generation: Callable[[], int],
        on_stall: Callable[[], None],
    ) -> None:
        # Belt-and-suspenders contra un doble-poller: si quedo un thread vivo de
        # una grabacion anterior, se le pide salir antes de arrancar el nuevo.
        if self._thread is not None and self._thread.is_alive():
            self.stop()
        self._stop.clear()
        with self._lock:
            self._frames = 0

        def _run():
            last_count = self._snapshot()
            last_change = time.time()
            fired = False
            # wait() en vez de sleep() para que stop() no bloquee hasta un poll
            # entero: stop_recording() corre en el thread del hook de teclado y
            # cualquier bloqueo ahi puede tumbar el low-level hook de Windows.
            while not self._stop.wait(self._poll_seconds):
                if current_generation() != generation or not is_recording():
                    return
                now_count = self._snapshot()
                if now_count != last_count:
                    last_count = now_count
                    last_change = time.time()
                    continue
                if not fired and (time.time() - last_change) >= self._stall_seconds:
                    fired = True
                    try:
                        on_stall()
                    finally:
                        return

        self._thread = threading.Thread(target=_run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Fire-and-forget: NO hace join(). stop_recording() corre en el thread
        del hook de teclado de pynput y cualquier bloqueo ahi (el thread del
        watchdog puede estar segundos adentro de sd.InputStream().start() sobre
        un dispositivo trabado) puede hacer que Windows suelte el low-level hook
        - justo el bug que esta rama arregla. El thread es daemon, sale solo en
        el proximo retorno de _stop.wait() y esta gated por generacion: un _run
        huerfano no puede actuar sobre una grabacion nueva."""
        self._stop.set()
        self._thread = None
