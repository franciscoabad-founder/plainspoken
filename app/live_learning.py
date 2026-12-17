"""
Plainspoken - Aprendizaje de correcciones en vivo (opt-in).

Tras pegar un dictado, observa via UI Automation (pywinauto) el campo de texto
con foco: toma una lectura base, espera unos segundos y vuelve a leer. Si el
usuario corrigio una parte pequena del texto pegado (<=3 palabras / <=40
chars), se lo pasa a vocabulary.learn_from_edit() para que Plainspoken aprenda la
correccion sin necesidad de editar en el inbox.

Todo es best-effort: si pywinauto no esta instalado, el campo no es legible,
o cualquier paso falla, es un no-op silencioso. Nunca bloquea el pipeline de
dictado (corre en su propio thread daemon).
"""

import sys
import time
import threading

sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.dirname(__import__("os").path.abspath(__file__))))
import config

_warned_missing_dep = False

# Limites del diff, iguales en espiritu a AutomaticDictionaryCorrectionTracker
# de FluidVoice: correcciones chicas y acotadas, nunca reescrituras completas.
MAX_WORDS = 3
MAX_CHARS = 40


def _read_focused_text() -> str | None:
    """Lee el texto del elemento con foco via UIA. None si no se puede."""
    global _warned_missing_dep
    try:
        from pywinauto import uia_defines
    except ImportError:
        if not _warned_missing_dep:
            _warned_missing_dep = True
            print("[LiveLearn] pywinauto no instalado; aprendizaje en vivo desactivado")
        return None
    try:
        from pywinauto.uia_element_info import UIAElementInfo
        from pywinauto.controls.uiawrapper import UIAWrapper
        iuia = uia_defines.IUIA()
        elem = iuia.iuia.GetFocusedElement()
        if elem is None:
            return None
        wrapper = UIAWrapper(UIAElementInfo(elem))
        # ValuePattern primero (inputs simples), TextPattern despues (editores).
        try:
            val = wrapper.iface_value.CurrentValue
            if val:
                return str(val)
        except Exception:
            pass
        try:
            doc = wrapper.iface_text.DocumentRange.GetText(-1)
            if doc:
                return str(doc)
        except Exception:
            pass
    except Exception:
        pass
    return None


def _bounded_diff(before: str, after: str) -> tuple[str, str] | None:
    """Prefix/suffix diff entre dos lecturas del campo. Devuelve
    (texto_original, texto_corregido) si el cambio es chico y acotado."""
    if before == after:
        return None
    # Prefijo comun
    i = 0
    max_i = min(len(before), len(after))
    while i < max_i and before[i] == after[i]:
        i += 1
    # Sufijo comun (sin solaparse con el prefijo)
    j = 0
    while (j < max_i - i
           and before[len(before) - 1 - j] == after[len(after) - 1 - j]):
        j += 1
    old_mid = before[i:len(before) - j].strip()
    new_mid = after[i:len(after) - j].strip()
    if not old_mid or not new_mid:
        return None  # Insercion o borrado puro; eso lo maneja el inbox.
    if len(old_mid) > MAX_CHARS or len(new_mid) > MAX_CHARS:
        return None
    if len(old_mid.split()) > MAX_WORDS or len(new_mid.split()) > MAX_WORDS:
        return None
    return old_mid, new_mid


# Estados de paste_service.paste_text() en los que el texto NO llego a la
# ventana: no hay nada que observar.
_NOT_PASTED = ("failed", "blocked_elevated", "blocked_elevated_not_copied")


def observe_after_paste(pasted_text: str, delay: float = 8.0, method: str | None = None):
    """Lanza (en thread propio) la observacion post-pegado. No-op si el
    feature esta desactivado en settings o si el texto no se pego."""
    if method in _NOT_PASTED:
        return
    if not config.get("live_learning_enabled"):
        return
    if not pasted_text or len(pasted_text.split()) < 2:
        return
    threading.Thread(
        target=_observe, args=(pasted_text, delay), daemon=True
    ).start()


def _observe(pasted_text: str, delay: float):
    try:
        time.sleep(0.6)  # deja asentar el paste antes de la lectura base
        baseline = _read_focused_text()
        if not baseline or pasted_text not in baseline:
            return
        time.sleep(delay)
        current = _read_focused_text()
        if current is None or current == baseline:
            return
        diff = _bounded_diff(baseline, current)
        if not diff:
            return
        old_mid, new_mid = diff
        # Solo aprende si lo corregido era parte de lo que Plainspoken pego.
        if old_mid.lower() not in pasted_text.lower():
            return
        from app import vocabulary
        vocabulary.learn_from_edit(old_mid, new_mid)
        print(f"[LiveLearn] Correccion aprendida: {old_mid!r} -> {new_mid!r}")
    except Exception as e:
        print(f"[LiveLearn] Error (no fatal): {e}")
