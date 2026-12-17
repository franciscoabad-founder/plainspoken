import threading
import time
from app.audio_watchdog import AudioWatchdog


def _run_watchdog(feed_schedule, stall_seconds=0.3, poll_seconds=0.05):
    calls = []
    wd = AudioWatchdog(stall_seconds=stall_seconds, poll_seconds=poll_seconds)
    wd.start(
        generation=1,
        is_recording=lambda: True,
        current_generation=lambda: 1,
        on_stall=lambda: calls.append(time.time()),
    )
    start = time.time()
    for delay, frames in feed_schedule:
        time.sleep(max(0.0, start + delay - time.time()))
        wd.note_frames(frames)
    time.sleep(stall_seconds + poll_seconds * 4)
    wd.stop()
    return calls


def test_stall_fires_when_frames_stop():
    calls = _run_watchdog([(0.0, 512), (0.05, 512), (0.1, 512)])
    assert len(calls) == 1


def test_no_stall_while_frames_keep_coming():
    # Alimenta frames sin parar y detiene el watchdog ANTES de que se cumpla
    # la ventana de stall: mientras entran frames, el stall no debe dispararse.
    # Margen amplio (poll a la mitad de la frecuencia de feed, stall 5x el
    # poll) para no flakear en Windows con el sistema con carga.
    calls = []
    wd = AudioWatchdog(stall_seconds=0.5, poll_seconds=0.1)
    wd.start(
        generation=1,
        is_recording=lambda: True,
        current_generation=lambda: 1,
        on_stall=lambda: calls.append(1),
    )
    for _ in range(20):
        time.sleep(0.05)
        wd.note_frames(512)
    wd.stop()
    assert calls == []


def test_stall_not_fired_after_generation_changes():
    calls = []
    wd = AudioWatchdog(stall_seconds=0.2, poll_seconds=0.05)
    gen = {"v": 1}
    wd.start(generation=1, is_recording=lambda: True,
             current_generation=lambda: gen["v"],
             on_stall=lambda: calls.append(1))
    wd.note_frames(512)
    gen["v"] = 2
    time.sleep(0.5)
    wd.stop()
    assert calls == []


def test_stop_does_not_join_blocked_thread():
    # stop() corre en el thread del hook de teclado: NUNCA debe bloquear.
    # Aca on_stall se cuelga a proposito; stop() tiene que volver al toque.
    release = threading.Event()
    wd = AudioWatchdog(stall_seconds=0.05, poll_seconds=0.02)
    wd.start(
        generation=1,
        is_recording=lambda: True,
        current_generation=lambda: 1,
        on_stall=lambda: release.wait(5.0),
    )
    time.sleep(0.2)  # deja que dispare on_stall y quede colgado
    t0 = time.time()
    wd.stop()
    assert time.time() - t0 < 0.3
    assert wd._thread is None
    release.set()


def test_stall_not_fired_when_not_recording():
    calls = []
    wd = AudioWatchdog(stall_seconds=0.2, poll_seconds=0.05)
    wd.start(generation=1, is_recording=lambda: False,
             current_generation=lambda: 1, on_stall=lambda: calls.append(1))
    wd.note_frames(512)
    time.sleep(0.5)
    wd.stop()
    assert calls == []
