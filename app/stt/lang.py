"""Idioma del dictado.

El usuario dicta en espanol, en ingles y mezclando los dos. Forzar "es" en
Whisper hacia que un dictado en ingles pudiera salir traducido; por eso el
dictado usa deteccion automatica ("auto"). Como la deteccion en audios cortos
a veces elige un idioma raro (portugues, gallego...), si detecta algo fuera
de `dictation_languages` se vuelve a transcribir con el idioma configurado.
"""
import config

_NAMES = {
    "spanish": "es", "english": "en", "portuguese": "pt", "galician": "gl",
    "catalan": "ca", "italian": "it", "french": "fr", "german": "de",
}


def is_auto(language) -> bool:
    return (language or "").strip().lower() in ("auto", "detect")


def normalize(language) -> str:
    """'Spanish' / 'spanish' / 'es' -> 'es'. '' si no se sabe."""
    lang = (language or "").strip().lower()
    if not lang:
        return ""
    if lang in _NAMES:
        return _NAMES[lang]
    return lang[:2] if len(lang) <= 3 else ""


def allowed() -> set[str]:
    langs = config.get("dictation_languages") or ["es", "en"]
    return {normalize(x) for x in langs if normalize(x)}


def fallback() -> str:
    lang = config.get("language")
    if not lang or is_auto(lang):
        return "es"
    return lang


def needs_retry(detected) -> bool:
    """True si la deteccion automatica eligio un idioma que el usuario no habla."""
    code = normalize(detected)
    return bool(code) and code not in allowed()
