"""Servicio robusto de pegado de texto.

Reemplaza el flujo simple de clipboard+Ctrl+V por uno con verificacion
de la secuencia del clipboard (para no pisar lo que el usuario copio
mientras se pegaba) y un fallback de inyeccion de unicode via SendInput
que no toca el clipboard en absoluto.
"""

import os
import sys
import time
import ctypes

try:
    import pyperclip
except Exception:  # pragma: no cover - dependencia opcional en algunos entornos
    pyperclip = None

try:
    import pyautogui
except Exception:  # pragma: no cover
    pyautogui = None

_IS_WINDOWS = sys.platform == "win32"


def _get_clipboard_seq() -> int:
    """Devuelve el numero de secuencia actual del clipboard de Windows.

    Sirve para detectar si algo mas escribio al clipboard entre dos
    instantes. Devuelve 0 si no estamos en win32 o si falla la llamada.
    """
    if not _IS_WINDOWS:
        return 0
    try:
        return int(ctypes.windll.user32.GetClipboardSequenceNumber())
    except Exception as e:
        print(f"[Paste] No se pudo leer GetClipboardSequenceNumber: {e}")
        return 0


# Estados de paste_text() cuando la ventana destino tiene un nivel de
# integridad mayor que Plainspoken (corre como administrador): Windows (UIPI)
# descarta en silencio el Ctrl+V y el SendInput hacia esa ventana, asi que ni
# se intenta. BLOCKED_ELEVATED = el texto quedo en el portapapeles;
# BLOCKED_ELEVATED_NOT_COPIED = no se copio (modo privado o fallo la copia).
BLOCKED_ELEVATED = "blocked_elevated"
BLOCKED_ELEVATED_NOT_COPIED = "blocked_elevated_not_copied"
BLOCKED_STATUSES = (BLOCKED_ELEVATED, BLOCKED_ELEVATED_NOT_COPIED)

# Resultado de target_elevation(): ok / blocked / unknown (unknown = se pega
# como siempre; "acceso denegado" al abrir el proceso destino es unknown).
TARGET_OK, TARGET_BLOCKED, TARGET_UNKNOWN = "ok", "blocked", "unknown"

_TOKEN_QUERY = 0x0008
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TOKEN_INTEGRITY_LEVEL = 25  # TokenIntegrityLevel


def _token_integrity(token) -> int | None:
    """RID del nivel de integridad de un token abierto (0x2000 medio, 0x3000
    alto/administrador). None si no se pudo leer."""
    from ctypes import wintypes
    adv = ctypes.windll.advapi32
    size = wintypes.DWORD(0)
    adv.GetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, None, 0, ctypes.byref(size))
    if not size.value:
        return None
    buf = ctypes.create_string_buffer(size.value)
    if not adv.GetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, buf, size, ctypes.byref(size)):
        return None
    # TOKEN_MANDATORY_LABEL { SID_AND_ATTRIBUTES { PSID Sid; DWORD Attr } }
    psid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
    adv.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
    adv.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)
    count = adv.GetSidSubAuthorityCount(ctypes.c_void_p(psid))[0]
    if count < 1:
        return None
    return int(adv.GetSidSubAuthority(ctypes.c_void_p(psid), count - 1)[0])


def _process_integrity(hproc) -> int | None:
    from ctypes import wintypes
    token = wintypes.HANDLE()
    if not ctypes.windll.advapi32.OpenProcessToken(hproc, _TOKEN_QUERY, ctypes.byref(token)):
        return None
    try:
        return _token_integrity(token)
    finally:
        ctypes.windll.kernel32.CloseHandle(token)


def _own_integrity() -> int | None:
    return _process_integrity(ctypes.windll.kernel32.GetCurrentProcess())


def _pid_integrity(pid: int) -> int | None:
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = wintypes.HANDLE
    hproc = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not hproc:
        return None  # incluye acceso denegado: no se sabe
    try:
        return _process_integrity(hproc)
    finally:
        k32.CloseHandle(hproc)


def _foreground_window() -> int:
    if not _IS_WINDOWS:
        return 0
    try:
        return int(ctypes.windll.user32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def _window_pid(hwnd: int) -> int:
    from ctypes import wintypes
    pid = wintypes.DWORD(0)
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def target_elevation(hwnd: int | None = None) -> str:
    """ok / blocked / unknown para la ventana `hwnd` (default: la de primer
    plano). blocked = el proceso destino tiene integridad MAYOR que la de
    Plainspoken. Nunca lanza."""
    if not _IS_WINDOWS:
        return TARGET_OK
    try:
        hwnd = _foreground_window() if hwnd is None else hwnd
        if not hwnd:
            return TARGET_UNKNOWN
        pid = _window_pid(hwnd)
        if not pid:
            return TARGET_UNKNOWN
        if pid == os.getpid():
            return TARGET_OK
        own, target = _own_integrity(), _pid_integrity(pid)
        if own is None or target is None:
            return TARGET_UNKNOWN
        return TARGET_BLOCKED if target > own else TARGET_OK
    except Exception as e:
        print(f"[Paste] No se pudo revisar el nivel de la ventana destino: {e}")
        return TARGET_UNKNOWN


def _blocked(text: str, leave_on_clipboard: bool) -> str:
    print("[Paste] La ventana destino es de administrador: no se puede pegar")
    if leave_on_clipboard and pyperclip is not None:
        try:
            pyperclip.copy(text)
            return BLOCKED_ELEVATED
        except Exception as e:
            print(f"[Paste] No se pudo dejar el texto en el portapapeles: {e}")
    return BLOCKED_ELEVATED_NOT_COPIED


def paste_text(text: str, leave_on_clipboard_if_blocked: bool = True) -> str:
    """Pega `text` en la ventana activa.

    Intenta primero el camino clipboard + Ctrl+V, con snapshot/restore
    condicionado por el numero de secuencia del clipboard para no pisar
    algo que el usuario haya copiado durante el pegado. Si algo falla en
    ese camino, cae a inyeccion directa de unicode via SendInput.

    Devuelve "clipboard", "sendinput" o "failed" segun el metodo que
    efectivamente logro pegar el texto (o "failed" si ninguno funciono).

    Si la ventana destino es de administrador y Plainspoken no, no se
    intenta: BLOCKED_ELEVATED (texto dejado en el portapapeles, para pegar
    con Ctrl+V) o BLOCKED_ELEVATED_NOT_COPIED (modo privado, que pasa
    `leave_on_clipboard_if_blocked=False`, o si la copia fallo).
    """
    if not _IS_WINDOWS:
        # Native keyboard events leave every clipboard format untouched.
        try:
            from pynput.keyboard import Controller
            Controller().type(text)
            return "keyboard"
        except Exception as exc:
            print(f"[Paste] Keyboard unavailable: {type(exc).__name__}")
            return "failed"

    hwnd = _foreground_window()
    if target_elevation(hwnd) == TARGET_BLOCKED:
        return _blocked(text, leave_on_clipboard_if_blocked)

    prev_clip = None
    seq_ours = None

    try:
        if pyperclip is None:
            raise RuntimeError("pyperclip no disponible")
        if pyautogui is None:
            raise RuntimeError("pyautogui no disponible")

        try:
            prev_clip = pyperclip.paste()
        except Exception as e:
            print(f"[Paste] No se pudo leer clipboard previo: {e}")
            prev_clip = None

        seq_before = _get_clipboard_seq()

        pyperclip.copy(text)
        # Leer la secuencia JUSTO despues de copiar: tras el sleep podria ser
        # la de otro programa que escribio en el medio.
        seq_ours = _get_clipboard_seq() or None
        time.sleep(0.05)

        # Revalidar el destino justo antes de inyectar: el foco pudo pasar a
        # una ventana de administrador mientras se transcribia/copiaba.
        now_hwnd = _foreground_window()
        if now_hwnd != hwnd and target_elevation(now_hwnd) == TARGET_BLOCKED:
            if not leave_on_clipboard_if_blocked:
                # Privado: el texto NO puede quedar en el portapapeles.
                if _scrub_private(prev_clip, seq_ours):
                    return BLOCKED_ELEVATED_NOT_COPIED
                print("[Paste] No se pudo sacar el texto privado del portapapeles")
                return BLOCKED_ELEVATED
            print("[Paste] El foco paso a una ventana de administrador: texto en el portapapeles")
            return BLOCKED_ELEVATED

        pyautogui.hotkey("ctrl", "v")

        time.sleep(0.25)

        if not _restore_if_ours(prev_clip, seq_ours):
            print("[Paste] Clipboard cambió durante el pegado, no se restaura")

        return "clipboard"

    except Exception as e:
        print(f"[Paste] Fallo camino clipboard ({e}), probando fallback SendInput")

        # Intentar restaurar el clipboard previo si la secuencia lo permite
        try:
            if prev_clip is not None:
                _restore_if_ours(prev_clip, seq_ours)
        except Exception as restore_err:
            print(f"[Paste] No se pudo restaurar clipboard en path de error: {restore_err}")

        try:
            if _send_unicode(text):
                return "sendinput"
        except Exception as fallback_err:
            print(f"[Paste] Fallback SendInput también falló: {fallback_err}")

        return "failed"


def _empty_clipboard() -> bool:
    """Ultimo recurso: vacia el portapapeles (OpenClipboard + EmptyClipboard)."""
    if not _IS_WINDOWS:
        return False
    try:
        u32 = ctypes.windll.user32
        if not u32.OpenClipboard(None):
            return False
        try:
            return bool(u32.EmptyClipboard())
        finally:
            u32.CloseClipboard()
    except Exception:
        return False


def _scrub_private(prev_clip, seq_ours, tries: int = 3, wait: float = 0.05) -> bool:
    """Saca el texto privado del portapapeles. True solo si es seguro que ya
    no esta: se restauro lo previo, otro programa ya lo piso (secuencia
    distinta y legible) o se vacio el portapapeles."""
    for i in range(tries):
        if _restore_if_ours(prev_clip, seq_ours):
            return True
        seq_now = _get_clipboard_seq()
        if seq_ours and seq_now and seq_now != seq_ours:
            return True  # alguien mas escribio despues: nuestro texto ya no esta
        if i < tries - 1:
            time.sleep(wait)
    return _empty_clipboard()


def _restore_if_ours(prev_clip, seq_ours) -> bool:
    """Restaura el portapapeles previo SOLO si nadie lo toco desde que
    copiamos. Una secuencia 0/None (lectura fallida) nunca autoriza."""
    if not seq_ours:
        return False
    seq_now = _get_clipboard_seq()
    if not seq_now or seq_now != seq_ours:
        return False
    try:
        pyperclip.copy(prev_clip if prev_clip is not None else "")
        return True
    except Exception as e:
        print(f"[Paste] No se pudo restaurar clipboard: {e}")
        return False


def _send_unicode(text: str) -> bool:
    """Inyecta `text` directamente via SendInput con KEYEVENTF_UNICODE.

    No usa el clipboard. Maneja pares surrogate correctamente porque
    itera sobre las unidades UTF-16 crudas del texto codificado.
    Envia en bloques de hasta 100 unidades por llamada a SendInput.
    Devuelve True si todas las llamadas reportaron el numero esperado
    de eventos inyectados.
    """
    if not _IS_WINDOWS:
        print("[Paste] _send_unicode no soportado fuera de win32")
        return False

    try:
        ULONG_PTR = ctypes.c_size_t
        wintypes = ctypes.wintypes

        KEYEVENTF_UNICODE = 0x0004
        KEYEVENTF_KEYUP = 0x0002
        INPUT_KEYBOARD = 1

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", wintypes.WORD),
                ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR),
            ]

        class _INPUTunion(ctypes.Union):
            _fields_ = [
                ("ki", KEYBDINPUT),
                # Padding para igualar el tamaño de MOUSEINPUT/HARDWAREINPUT
                # en la union real de Windows (no se usan aqui).
                ("padding", ctypes.c_byte * 32),
            ]

        class INPUT(ctypes.Structure):
            _fields_ = [
                ("type", wintypes.DWORD),
                ("union", _INPUTunion),
            ]

        SendInput = ctypes.windll.user32.SendInput
        SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
        SendInput.restype = wintypes.UINT

        # Unidades UTF-16LE (2 bytes cada una), incluyendo surrogate pairs.
        raw = text.encode("utf-16-le")
        units = [
            int.from_bytes(raw[i:i + 2], "little")
            for i in range(0, len(raw), 2)
        ]

        if not units:
            return True

        BLOCK = 100
        for start in range(0, len(units), BLOCK):
            chunk = units[start:start + BLOCK]
            inputs = []
            for unit in chunk:
                down = INPUT(
                    type=INPUT_KEYBOARD,
                    union=_INPUTunion(
                        ki=KEYBDINPUT(0, unit, KEYEVENTF_UNICODE, 0, 0)
                    ),
                )
                up = INPUT(
                    type=INPUT_KEYBOARD,
                    union=_INPUTunion(
                        ki=KEYBDINPUT(
                            0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0
                        )
                    ),
                )
                inputs.append(down)
                inputs.append(up)

            n = len(inputs)
            arr = (INPUT * n)(*inputs)
            sent = SendInput(n, arr, ctypes.sizeof(INPUT))
            if sent != n:
                print(
                    f"[Paste] SendInput envió {sent}/{n} eventos en el bloque, "
                    "se considera fallo"
                )
                return False

        return True

    except Exception as e:
        print(f"[Paste] Excepción en _send_unicode: {e}")
        return False


if __name__ == "__main__":
    print("[Paste] Esperando 3 segundos, enfocá una ventana de texto...")
    time.sleep(3)
    method = paste_text("prueba de paste_service áéíóú 🚀")
    print(f"[Paste] Método usado: {method}")
