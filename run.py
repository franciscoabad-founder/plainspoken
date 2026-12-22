"""
Plainspoken - Main entry point. Starts all components:
  1. Web app (FastAPI on localhost:5000)
  2. Folder watcher (background)
  3. Dictation app (overlay + tray + hotkey)
"""

import sys
import os

if sys.stdout is None or sys.stderr is None:
    try:
        _log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "flow_runtime.log")
        # Rotacion simple al arrancar: llego a pesar 85 MB. Un solo respaldo (.1).
        try:
            if os.path.getsize(_log_path) > 10 * 1024 * 1024:
                os.replace(_log_path, _log_path + ".1")
        except OSError:
            pass  # no existe, o esta abierto por otro proceso: se sigue anexando
        _f = open(_log_path, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = _f
        if sys.stderr is None:
            sys.stderr = _f
    except Exception:
        pass

# MUST run before any import that touches faster_whisper / ctranslate2.
# pip-installed nvidia-cublas-cu12 and nvidia-cudnn-cu12 put DLLs in
# site-packages/nvidia/*/bin/ which Windows does not search by default.
# Both add_dll_directory AND PATH are needed: ctranslate2 does lazy
# LoadLibrary calls at inference time that only search PATH.
if sys.platform == "win32":
    import site
    from pathlib import Path as _Path
    _dll_dirs = []
    for _sp in site.getsitepackages():
        _nvidia_root = _Path(_sp) / "nvidia"
        if _nvidia_root.is_dir():
            for _pkg in _nvidia_root.iterdir():
                _bin = _pkg / "bin"
                if _bin.is_dir():
                    try:
                        os.add_dll_directory(str(_bin))
                    except Exception:
                        pass
                    _dll_dirs.append(str(_bin))
    if _dll_dirs:
        os.environ["PATH"] = os.pathsep.join(_dll_dirs) + os.pathsep + os.environ.get("PATH", "")

import threading
import argparse
import time
import socket

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
from db.models import init_db
from app.log_setup import setup_logging
from app.vocabulary import seed_vocabulary
from app.brain_sync import sync_pending_on_startup, start_periodic_retry


# ---------------------------------------------------------------------------
# Single-instance guard
# ---------------------------------------------------------------------------
# Root cause of the "text pasted 2-3 times" bug: nothing ever stopped a second
# Plainspoken process (autostart task + manual run, or an orphaned process surviving
# sleep/wake) from registering its own global keyboard hook and independently
# recording/transcribing/pasting the same hotkey press. A named Windows mutex
# is used instead of a PID lockfile because Windows releases it automatically
# when the owning process dies for ANY reason (crash included), so it can
# never get stuck "locked" by a process that no longer exists.
_instance_mutex_handle = None


def _acquire_single_instance_lock(
    mutex_name: str = "Global\\FlowVoiceProductivitySuite_SingleInstance",
) -> bool:
    """Return True if this process holds the lock, False if another Plainspoken
    instance already holds it. No-op (always True) off Windows.

    `mutex_name` is only overridden by tests: exercising this against a
    throwaway name lets a test simulate two "instances" contending for a
    lock without touching the real global mutex (which could interfere with
    a real Plainspoken process running on the machine)."""
    global _instance_mutex_handle
    if sys.platform != "win32":
        return True
    import ctypes
    ERROR_ALREADY_EXISTS = 183
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.CreateMutexW(None, False, mutex_name)
    if not handle:
        return True  # Couldn't create the mutex; don't block startup over it.
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        # Don't hold on to this handle: keeping it open keeps the kernel
        # object alive even after the other process dies, which permanently
        # dooms the FLOW_RESTART retry loop above (the child would never be
        # able to acquire the lock, since it never let go of its own losing
        # handle from the first attempt). See task-12c-fixes.md Critical A.
        kernel32.CloseHandle(handle)
        return False
    _instance_mutex_handle = handle
    return True


def _retry_until(check, timeout: float = 30.0, interval: float = 0.5) -> bool:
    """Reintenta `check()` hasta que devuelva True, o hasta agotar `timeout`
    (paso de `interval`). Devuelve el ultimo resultado de `check()`."""
    deadline = time.time() + timeout
    while True:
        if check():
            return True
        if time.time() >= deadline:
            return False
        time.sleep(interval)


def _ask_running_instance_to_show() -> None:
    """Best-effort: POST /api/app/show a la instancia que ya corre. Nunca lanza."""
    if os.environ.get("FLOW_RESTART") == "1":
        return  # un auto-restart que perdio la carrera no debe abrir ventanas
    try:
        import urllib.request
        port = config.get("web_port") or 5000
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/app/show",
                                     data=b"", method="POST")
        urllib.request.urlopen(req, timeout=3).read()
    except Exception as e:
        print(f"[Plainspoken] No se pudo pedir a la instancia viva que se muestre: {e}")


def _gate_with_restart_retry(check) -> bool:
    """Corre `check()`; si falla y el proceso se lanzo con FLOW_RESTART=1
    (via _restart_flow_process en app/dictation.py), reintenta hasta 30s antes
    de rendirse - el proceso viejo puede tardar unos segundos en soltar el
    mutex/puerto despues de lanzar a este hijo. Sin esa env var el
    comportamiento es identico al de antes: un solo chequeo, sin loop."""
    if check():
        return True
    if os.environ.get("FLOW_RESTART") == "1":
        return _retry_until(check)
    return False


def _ensure_icon():
    icon_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon.ico")
    if not os.path.exists(icon_path):
        try:
            from PIL import Image, ImageDraw
            img = Image.new("RGB", (64, 64), color=(26, 26, 46))
            draw = ImageDraw.Draw(img)
            draw.rounded_rectangle([24, 8, 40, 36], radius=8, fill=(0, 200, 100))
            draw.arc([16, 24, 48, 48], 0, 180, fill=(0, 200, 100), width=3)
            draw.line([32, 48, 32, 58], fill=(0, 200, 100), width=3)
            draw.line([22, 58, 42, 58], fill=(0, 200, 100), width=3)
            img.save(icon_path, format="ICO")
        except Exception as e:
            print(f"[Plainspoken] Error generating icon: {e}")
    return icon_path


def start_web_server():
    """Start FastAPI web server in a background thread."""
    import uvicorn
    # Import here to avoid circular imports
    from web.api import app, startup_recovery
    # Recuperacion explicita de reuniones huerfanas (ya no corre al importar).
    startup_recovery()
    port = config.get("web_port")
    host = config.get("web_host") or "127.0.0.1"
    uvicorn.run(app, host=host, port=port, log_level="warning")


def start_watcher():
    """Start the folder watcher in a background thread."""
    from app.watcher import start_watcher as sw
    observer = sw()
    return observer


def start_dictation(no_overlay=False, no_tray=False):
    """Start the dictation app (blocks on main thread for overlay)."""
    from app.dictation import main as dictation_main
    # We need to manipulate sys.argv for the argparse in dictation
    argv = []
    if no_overlay:
        argv.append("--no-overlay")
    if no_tray:
        argv.append("--no-tray")
    if config.get("cleanup_enabled"):
        argv.append("--cleanup")

    old_argv = sys.argv
    sys.argv = ["dictation"] + argv
    try:
        dictation_main()
    finally:
        sys.argv = old_argv


def main():
    import traceback
    from datetime import datetime
    import urllib.request

    log_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "flow_startup.log")
    
    def log_startup(msg):
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
            
    try:
        parser = argparse.ArgumentParser(description="Plainspoken - Voice Productivity Suite")
        parser.add_argument("--no-overlay", action="store_true", help="Disable dictation overlay")
        parser.add_argument("--no-tray", action="store_true", help="Disable tray icon")
        parser.add_argument("--no-dictation", action="store_true", help="Only start web + watcher")
        parser.add_argument("--no-watcher", action="store_true", help="Disable folder watcher")
        parser.add_argument("--web-only", action="store_true", help="Only start web server")
        parser.add_argument("--headless", action="store_true", help="No native window (headless)")
        parser.add_argument("--hidden", action="store_true", help="Start with native window hidden")
        args = parser.parse_args()
        portable = sys.platform != "win32"
        if portable:
            args.no_overlay = args.no_tray = True
            if sys.platform == "linux":
                from app import recorder
                if recorder.sd is None or os.getenv("WAYLAND_DISPLAY") or not os.getenv("DISPLAY"):
                    args.no_dictation = True

        log_startup("Iniciando arranque de Plainspoken")

        if not _gate_with_restart_retry(_acquire_single_instance_lock):
            log_startup("ABORTADO: ya hay una instancia de Plainspoken corriendo (mutex ocupado)")
            print("[Plainspoken] Ya hay una instancia de Plainspoken corriendo. Cerrando esta copia.")
            # Click en el icono de la barra de tareas con la app escondida en
            # el tray: antes esta copia moria en silencio y no pasaba nada.
            # Ahora le pide a la instancia viva que muestre su ventana.
            _ask_running_instance_to_show()
            return

        # Init logging
        setup_logging()

        # Init DB
        init_db(str(config.DB_PATH))
        print("[Plainspoken] Database initialized")

        # Seed vocabulary
        seed_vocabulary()
        print("[Plainspoken] Vocabulary seeded")

        # Retry unsynced meetings on startup and every 3 min thereafter (non-blocking)
        sync_pending_on_startup()
        start_periodic_retry(interval_seconds=180)
        print("[Plainspoken] Brain sync scheduled")

        from app.llm_service import start_warmup_retry_thread
        start_warmup_retry_thread()
        print("[Plainspoken] LLM warmup scheduled")

        from app.context_detector import start_context_detector
        start_context_detector()
        print("[Plainspoken] Context detector active")

        from app.db_backup import start_backup_thread
        start_backup_thread()
        print("[Plainspoken] Backup diario de la DB programado")

        print("=" * 55)
        print("  Plainspoken - Voice Productivity Suite")
        print("=" * 55)
        print(f"  Web App:    http://localhost:{config.get('web_port')}")
        print(f"  Whisper:    {config.get('whisper_model')}")
        print(f"  Ollama:     {config.get('ollama_model')}")
        print(f"  Hotkey:     {config.get('hotkey')}")
        print(f"  Watch dir:  {config.resolve_watch_folder()}")
        print("=" * 55)

        # 1. Start web server (background thread)
        port = config.get("web_port")

        def _port_free() -> bool:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                return s.connect_ex(('127.0.0.1', port)) != 0

        if not _gate_with_restart_retry(_port_free):
            log_startup(
                f"ABORTADO: puerto {port} ya esta en uso, no se puede iniciar el servidor web "
                f"(cierra el proceso que lo ocupa o cambia web_port en settings.json)"
            )
            print(f"[Plainspoken] ABORTADO: puerto {port} ya esta en uso. No se inicia Plainspoken.")
            return

        log_startup("iniciando servidor")
        web_thread = threading.Thread(target=start_web_server, daemon=True)
        web_thread.start()
        print(f"[Plainspoken] Web server starting on port {port}")

        if args.web_only:
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                pass
            return

        # 2. Start watcher (background)
        if not args.no_watcher:
            try:
                start_watcher()
                print("[Plainspoken] Folder watcher active")
            except Exception as e:
                print(f"[Plainspoken] Watcher error (non-fatal): {e}")

        # Wait for server to be ready
        url = f"http://localhost:{config.get('web_port')}"
        server_ready = False
        for _ in range(15):
            try:
                urllib.request.urlopen(url, timeout=1)
                server_ready = True
                break
            except Exception:
                time.sleep(1)
                
        if server_ready:
            log_startup(f"servidor arriba en {config.get('web_port')}")
        else:
            log_startup(f"ERROR: servidor no respondio en 15s, puerto {config.get('web_port')} probablemente no levanto")
            print("[Plainspoken] ERROR: servidor no respondio en 15s")

        # 3. Start dictation (background thread, blocks its own thread for overlay)
        if not args.no_dictation:
            dictation_thread = threading.Thread(
                target=start_dictation,
                kwargs={"no_overlay": args.no_overlay, "no_tray": args.no_tray},
                daemon=True
            )
            dictation_thread.start()
            print("[Plainspoken] Dictation app started")

        # 4. Start pywebview (Main thread, blocks)
        if portable or not (config.BASE_DIR / ".first-dictation-shown").exists():
            url += "/start"
        if portable and not args.headless:
            import webbrowser
            if server_ready and not args.hidden:
                webbrowser.open(url)
            args.headless = True

        if not args.headless:
            log_startup("creando ventana webview")
            import webview
            icon_path = _ensure_icon()
            w = webview.create_window("Plainspoken", url, width=1024, height=768, text_select=True, hidden=args.hidden)
            
            def on_closing():
                # Return False to cancel the native close: this only hides the
                # window and must NEVER let pywebview proceed to destroy/clean
                # up the window (that path deletes the user data folder while
                # the app is still running, which is the source of the
                # "Failed to delete user data folder" crash seen on 12 jul).
                log_startup("evento closing: ventana ocultada (cierre voluntario del usuario)")
                w.hide()
                return False

            def on_closed():
                # Only fires when the window is actually destroyed (e.g. via
                # quit_app's w.destroy()), never from on_closing's hide-only
                # path above. Logged separately so a real crash (no "closed"
                # entry before the process dies) is distinguishable from a
                # deliberate quit.
                log_startup("evento closed: ventana pywebview destruida")

            def mark_opened():
                try:
                    (config.BASE_DIR / ".first-dictation-shown").touch()
                except OSError:
                    pass

            w.events.loaded += mark_opened
            w.events.closing += on_closing
            w.events.closed += on_closed

            # A partir de aca la ventana de notas de reunion puede abrirse como
            # ventana nativa de esta misma app en vez de salirse al navegador.
            from app import desktop_window
            desktop_window.mark_gui_running(True)

            try:
                log_startup("webview iniciado")
                webview.start(icon=icon_path if os.path.exists(icon_path) else None)
            except Exception as e:
                log_startup(f"error en pywebview: {e}")
                print(f"[Plainspoken] pywebview error: {e}")
                try:
                    while True:
                        time.sleep(1)
                except KeyboardInterrupt:
                    pass
        else:
            log_startup("modo headless, saltando webview")
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                pass

    except Exception:
        import traceback
        from datetime import datetime
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "flow_startup.log"), "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] EXCEPCION FATAL:\n")
            traceback.print_exc(file=f)
        raise

if __name__ == "__main__":
    main()
