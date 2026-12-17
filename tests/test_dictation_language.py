"""El dictado respeta el idioma y las palabras de quien habla (8-nov-2026).

Caso real del 7-nov: Whisper transcribio bien un dictado en ingles con una
cola en espanol, y la limpieza previa al pegado lo tradujo entero al espanol y
lo reescribio. Ahora la limpieza que cambia la mayoria de las palabras se
descarta y se pega lo de Whisper, y Whisper usa deteccion automatica."""
from app import dictation
from app.stt import lang as stt_lang

RAW = ("Reconnected. You should have access, but I don't know if you have enough "
       "access. So I have logged in to Supabase in the right project in your internal "
       "browser. Use that and do what you need until you can't. Incluida el bucket, "
       "el databases, etc. Así que pueda ser usable y testable por mi cliente.")

TRANSLATED = ("Recuperado. Deberías tener acceso, aunque no sé si será suficiente. "
              "He iniciado sesión en Supabase en el proyecto correcto dentro de su "
              "navegador interno. Úsalo y realiza las tareas necesarias hasta impedir "
              "tu progreso. Incluyendo los buckets y las bases de datos, para que sea "
              "utilizable y testeable por mi cliente.")

PUNCTUATED = ("Reconnected. You should have access, but I don't know if you have enough "
              "access. So I have logged in to Supabase in the right project in your "
              "internal browser. Use that and do what you need until you can't.\n\n"
              "Incluida el bucket, el databases, etc. Así que pueda ser usable y "
              "testable por mi cliente.")


def test_traduccion_se_descarta():
    assert not dictation._cleanup_output_ok(RAW, TRANSLATED)


def test_solo_puntuacion_se_acepta():
    assert dictation._cleanup_output_ok(RAW, PUNCTUATED)


def test_quitar_muletillas_y_bullets_se_acepta():
    raw = "eh necesito tres cosas mmm la primera revisar el contrato la segunda mandar la factura"
    clean = ("Necesito tres cosas:\n- La primera, revisar el contrato.\n"
             "- La segunda, mandar la factura.")
    assert dictation._cleanup_output_ok(raw, clean)


def test_reescritura_en_el_mismo_idioma_se_descarta():
    raw = "dile a Luis que mañana no puedo y que lo vemos el jueves en la tarde mejor"
    rewritten = "Informa a Luis de mi indisponibilidad; propongo reunirnos el jueves por la tarde."
    assert not dictation._cleanup_output_ok(raw, rewritten)


def test_idioma_de_dictado_default_auto(monkeypatch):
    monkeypatch.setattr(dictation.config, "get", lambda k, d=None: None)
    assert dictation._dictation_language() == "auto"


def test_deteccion_fuera_de_es_en_reintenta():
    assert stt_lang.is_auto("auto")
    assert not stt_lang.needs_retry("Spanish")
    assert not stt_lang.needs_retry("english")
    assert not stt_lang.needs_retry("en")
    assert stt_lang.needs_retry("portuguese")
    assert stt_lang.needs_retry("gl")
    assert not stt_lang.needs_retry(None)


def test_realtime_usa_pista_es_cuando_es_auto(monkeypatch):
    vals = {"dictation_language": "auto", "elevenlabs_language_hint": None}
    monkeypatch.setattr(dictation.config, "get", lambda k, d=None: vals.get(k))
    assert dictation._realtime_language() == "es"
    vals["dictation_language"] = "en"
    assert dictation._realtime_language() == "en"
