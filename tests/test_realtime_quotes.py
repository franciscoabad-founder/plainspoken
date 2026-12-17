"""Comillas espurias de ElevenLabs Scribe realtime (strip_spurious_quotes)."""
from app.stt.elevenlabs_realtime import strip_spurious_quotes as f


def test_real_examples_from_log():
    assert f('Ayer hicimos el "deploy" a "production".') == 'Ayer hicimos el deploy a production.'
    assert f('¿Qué está pasando con el "flow" que esté escribiendo?') == \
        '¿Qué está pasando con el flow que esté escribiendo?'
    assert f('Este tema de "strategies", no sé qué hice.') == 'Este tema de strategies, no sé qué hice.'
    assert f('estoy haciendo esta "reverse engineering" con Luca') == \
        'estoy haciendo esta reverse engineering con Luca'
    assert f('Hay que subir el "churn rate" al reporte y bajó el "retention".') == \
        'Hay que subir el churn rate al reporte y bajó el retention.'
    assert f('solo falta el "sign off" de legal') == 'solo falta el sign off de legal'
    assert f('el "follow-up" es el martes') == 'el follow-up es el martes'


def test_curly_quotes():
    assert f('el “deploy” de hoy') == 'el deploy de hoy'


def test_three_words_removed_four_kept():
    assert f('es más "short and sweet" así') == 'es más short and sweet así'
    s = 'me dijo "this is not ready" ayer'
    assert f(s) == s


def test_real_quoted_sentence_stays():
    s = 'Y entonces me dijo: "No vamos a lanzar hasta el lunes, revisa todo." Y se fue.'
    assert f(s) == s
    s2 = 'El cartel dice "Cerrado." y nada más'
    assert f(s2) == s2


def test_user_said_comillas_or_quote():
    s = 'pon entre comillas "deploy" por favor'
    assert f(s) == s
    s2 = 'write quote "hello" end quote'
    assert f(s2) == s2


def test_noop_cases():
    assert f(None) is None
    assert f('') == ''
    assert f('sin comillas aquí') == 'sin comillas aquí'
    assert f('una comilla suelta " aquí y nada') == 'una comilla suelta " aquí y nada'
