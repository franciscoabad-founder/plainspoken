"""
Plainspoken - Fachada de LLM (cleanup, minutas, titulos). Delega al proveedor activo.

Antes esto era app/ollama_service.py entero, especifico de Ollama. Al agregar
soporte para proveedores en la nube (Claude/OpenAI/Groq) se separo en dos:
- app/llm/local_ollama.py y app/llm/cloud.py: SOLO el "mandar un prompt, traer
  texto de vuelta" que varia por proveedor.
- Este archivo: la construccion de prompts (cleanup, minuta, titulo), que es
  texto puro y NO varia con el proveedor, mas las mismas funciones publicas de
  siempre para que dictation.py/watcher.py/web/api.py no cambien ni una linea.

Nombre del modulo cambiado de ollama_service.py a llm_service.py porque
"ollama" ya no es correcto una vez que puede hablar con Claude u OpenAI -
"whisper_service.py" no se renombro porque "Whisper" sigue siendo un nombre
valido para las APIs de transcripcion en la nube tambien.
"""

import config
from app.llm import get_llm_provider


_dictation_cache: dict = {}


def _dictation_provider():
    """Proveedor para tareas de dictado push-to-talk (cleanup y app_prompt_rules).
    Usa dictation_llm_provider si esta configurado; si no, cae a llm_provider.
    `dictation_llm_model` (+ `dictation_reasoning_effort`) fija un modelo chico
    y rapido para el dictado sin tocar el de las minutas."""
    name = config.get("dictation_llm_provider") or config.get("llm_provider")
    model = (config.get("dictation_llm_model") or "").strip()
    if model and name in ("groq", "openai", "openrouter"):
        effort = (config.get("dictation_reasoning_effort") or "").strip()
        key = (name, model, effort)
        if key not in _dictation_cache:
            from app.llm.cloud import CloudLLM
            extra = {"reasoning_effort": effort} if effort else {}
            _dictation_cache[key] = CloudLLM(name, model_override=model, extra_body=extra)
        return _dictation_cache[key]
    return get_llm_provider(name)


def _meeting_provider():
    """Proveedor para tareas de reuniones (minutas y titulos).
    Usa llm_provider (que puede ser 'local' para Ollama o en la nube)."""
    return get_llm_provider(config.get("llm_provider"))


def _provider():
    """Fallback / compatibilidad con callers genericos."""
    return _meeting_provider()


import contextlib as _contextlib
import re as _re


_cheap_model_broken = False


@_contextlib.contextmanager
def _cheap_model():
    """Durante el bloque, el proveedor chatgpt usa `meeting_cheap_model`
    (resumenes parciales, condensado, titulo). Otros proveedores: sin cambio."""
    token = None
    cheap = (config.get("meeting_cheap_model") or "").strip()
    if cheap and not _cheap_model_broken and config.get("llm_provider") == "chatgpt":
        from app.llm import chatgpt
        token = chatgpt.model_override.set(cheap)
    try:
        yield
    finally:
        if token is not None:
            from app.llm import chatgpt
            chatgpt.model_override.reset(token)


def _cheap_call(generate, prompt):
    """generate(prompt) con el modelo chico; si el plan lo rechaza (400/404
    de modelo: no cae al fallback por regla), se reintenta con el modelo
    normal y se deja de usar el chico en este proceso."""
    global _cheap_model_broken
    try:
        with _cheap_model():
            return generate(prompt)
    except Exception as e:
        status = getattr(e, "status", None)
        if not _cheap_model_broken and status in (400, 404) and config.get("llm_provider") == "chatgpt":
            print(f"[LLM] Modelo chico rechazado ({e}); se usa el modelo normal")
            _cheap_model_broken = True
            return generate(prompt)
        raise


_FILLER = _re.compile(
    r"(?im)^\s*(?:[*_>\-]\s*)*(?:minuta (?:preparada|generada|elaborada) por.*|"
    r"(?:este|el) (?:resumen|documento|acta) (?:fue|ha sido) (?:generad|preparad|elaborad).*|"
    r"\*?nota:? (?:este|esta) (?:resumen|minuta).*(?:ia|inteligencia artificial|asistente).*|"
    r"¿?(?:quieres|te gustaría|deseas) que (?:prepare|genere|haga|amplíe|redacte).*|"
    r"would you like me to.*)\s*$")


def strip_ai_filler(summary: str) -> str:
    """Saca relleno del LLM al FINAL de la minuta ('Minuta preparada por el
    asistente de IA...', '¿Quieres que prepare...?'): ensuciaba el brain.
    Solo mira las ultimas lineas: una vineta legitima en el medio ("El acta
    fue preparada por el notario") no se toca."""
    if not summary:
        return summary
    lines = summary.rstrip().split("\n")
    removed = 0
    while lines and removed < 4:
        last = lines[-1].strip()
        if not last or _re.fullmatch(r"-{3,}|\*{3,}|_{3,}", last):
            lines.pop()
            continue
        if _FILLER.fullmatch(lines[-1]):
            lines.pop()
            removed += 1
            continue
        break
    out = "\n".join(lines).rstrip()
    return _re.sub(r"\n{3,}", "\n\n", out).strip()


def fast_cleanup(timeout: float):
    """Context manager para el cleanup del dictado: el proveedor en la nube hace
    UN solo intento (sin sleeps de reintento) con ese timeout y registra
    cooldown tras un 429. Otros proveedores lo ignoran."""
    from app.llm.cloud import fast_mode
    return fast_mode(timeout)


def cleanup_cooldown_remaining() -> float:
    """Segundos de cooldown (por 429) que le quedan al proveedor de dictado;
    0 si no aplica o se puede llamar."""
    try:
        fn = getattr(_dictation_provider(), "cooldown_remaining", None)
        return float(fn()) if fn else 0.0
    except Exception:
        return 0.0


def generate_raw(prompt: str, system: str = "") -> str:
    """Manda un prompt ya armado tal cual, sin plantilla. Para el caso de
    app_prompt_rules (cleanup por app especifica en dictation.py), donde el
    prompt ya viene completo desde un archivo de prompts/ del usuario."""
    return _dictation_provider().generate(prompt, system)


async def generate_raw_async(prompt: str, system: str = "") -> str:
    return await _dictation_provider().generate_async(prompt, system)


_CLEANUP_FALLBACK = (
    "Fix only punctuation, capitalization and obvious speech recognition errors "
    "in this dictated text. Keep every word in the language it was spoken "
    "(Spanish, English or mixed); never translate or rephrase. "
    "Return ONLY the corrected text.\n\nText: {text}"
)


def cleanup_text(text: str, vocab_context: str = "") -> str:
    """Remove filler words, fix punctuation, apply vocab context."""
    template = config.get_prompt("cleanup")
    if not template:
        template = _CLEANUP_FALLBACK
    prompt = template.replace("{text}", text).replace("{vocab_context}", vocab_context or "N/A")
    return _dictation_provider().generate(prompt)


async def cleanup_text_async(text: str, vocab_context: str = "") -> str:
    template = config.get_prompt("cleanup")
    if not template:
        template = _CLEANUP_FALLBACK
    prompt = template.replace("{text}", text).replace("{vocab_context}", vocab_context or "N/A")
    return await _dictation_provider().generate_async(prompt)


def _build_summary_prompt(transcript: str, focus: str = None, notes: str = None,
                          template_name: str = None) -> str:
    """Arma el prompt de la minuta a partir de la plantilla elegida.

    Placeholders soportados: {transcript}, {focus}, {notes}. Si la plantilla no
    los declara pero hay contenido, se anexan al final en vez de perderse - asi
    las plantillas viejas del usuario siguen funcionando al agregar notas."""
    template = ""
    if template_name and template_name != "minuta":
        template = config.get_prompt(template_name)
    if not template:
        template = config.get_prompt("minuta")
    if not template:
        template = (
            "Genera una minuta ejecutiva en Markdown de esta transcripción, "
            "con estas secciones: Resumen ejecutivo, Decisiones, Action items, "
            "Próximos pasos.\n\nTranscripción:\n{transcript}"
        )

    if focus and "{focus}" not in template:
        template += ("\n\nEl propósito de esta reunión fue: '{focus}'. "
                     "Asegúrate de centrar tu resumen en esto.")

    # Las notas del usuario mandan sobre el transcript: son lo que el decidio
    # que importaba mientras pasaba la reunion (misma idea que Granola).
    if notes and "{notes}" not in template:
        template += (
            "\n\nDurante la reunión, el usuario tomó estas notas a mano:\n{notes}\n"
            "Úsalas como esqueleto y prioridad de la minuta: cada punto que él "
            "anotó debe aparecer, completado y contextualizado con la "
            "transcripción. Respeta sus palabras y su criterio de qué importa; "
            "agrega del transcript solo lo que aporte."
        )

    prompt = template.replace("{transcript}", transcript)
    prompt = prompt.replace("{focus}", focus or "")
    # Una plantilla con {notes} y sin notas no debe quedar con un hueco en
    # blanco: el modelo lo lee como "no habia nada" y se inventa el vacio.
    prompt = prompt.replace("{notes}", notes or "(el usuario no tomo notas en esta reunion)")
    return prompt


# Presupuesto de caracteres por request de minuta. Por encima de esto se hace
# map-reduce (trocear + combinar) en vez de mandar todo el transcript de una.
# Motivo: reuniones largas (32k+ chars) reventaban con 413 Payload Too Large
# contra Groq /chat/completions (reunion 124, 2026-09-07).
#
# 24000 parecia seguro (~6k tokens) pero NO lo era: el 413 de Groq es un limite
# de bytes del request HTTP completo, no de tokens del modelo, y un chunk de
# 24000 chars sumado al texto de envoltura del prompt ("Esta es la parte X de
# Y...", la plantilla de minuta con sus instrucciones) volvia a pasar el limite
# real (reunion 93, recuperada 2026-09-08 con esta misma constante en 24000 y
# reventando igual). Se baja con margen real para la envoltura.
SUMMARY_MAX_CHARS = 14000
# Con el plan de ChatGPT (contexto grande, sin el limite de bytes de Groq) una
# reunion de 2 h entra entera: una sola llamada da una minuta mas coherente y
# gasta menos cupo que el map-reduce.
CHATGPT_SUMMARY_MAX_CHARS = 120000


def _summary_budget() -> int:
    return CHATGPT_SUMMARY_MAX_CHARS if config.get("llm_provider") == "chatgpt" else SUMMARY_MAX_CHARS


def _chunk_text(text: str, size: int) -> list[str]:
    """Trocea por parrafos sin cortar palabras a la mitad; cae a corte duro si
    un parrafo solo ya excede `size`."""
    chunks: list[str] = []
    current = ""
    for para in text.split("\n"):
        if len(current) + len(para) + 1 <= size:
            current += para + "\n"
        else:
            if current.strip():
                chunks.append(current.strip())
            if len(para) <= size:
                current = para + "\n"
            else:
                for i in range(0, len(para), size):
                    chunks.append(para[i:i + size])
                current = ""
    if current.strip():
        chunks.append(current.strip())
    return chunks or [text]


def _map_reduce_summary(transcript: str, focus, notes, template_name, generate) -> str:
    """Resume un transcript largo en dos fases: resume cada trozo (map) y luego
    combina los resumenes parciales en una minuta final (reduce). `generate` es
    una funcion prompt->texto (sincrona o pre-resuelta) del proveedor activo."""
    budget = _summary_budget()
    chunks = _chunk_text(transcript, budget)
    partials = []
    for idx, ch in enumerate(chunks, 1):
        p = (f"Esta es la parte {idx} de {len(chunks)} de la transcripcion de una "
             f"reunion (cada linea empieza con [Nombre] de quien habla). Resume SOLO "
             f"esta parte en vinetas concisas: temas, decisiones, action items con "
             f"responsable y fecha si se dicen, cifras, y todos los nombres propios "
             f"(personas, empresas, proyectos, herramientas) tal como aparecen. No "
             f"inventes nada.\n\nTranscripcion (parte {idx}):\n{ch}")
        partials.append(_cheap_call(generate, p))

    combined = "\n\n".join(f"--- Resumen parcial {i} ---\n{s}"
                           for i, s in enumerate(partials, 1))
    # Reunion muy larga: los parciales juntos tambien pueden pasar el limite
    # del request (413 de Groq, reunion 200 de 1h35, 16-oct-2026). Se
    # condensan por grupos hasta que entren, sin perder nombres ni compromisos.
    rounds = 0
    while len(combined) > budget and rounds < 3:
        rounds += 1
        groups = _chunk_text(combined, budget)
        condensed = []
        for g in groups:
            condensed.append(_cheap_call(generate, (
                "Estos son resumenes parciales consecutivos de una misma reunion. "
                "Condensalos en vinetas mas cortas SIN perder decisiones, action "
                "items (con responsable y fecha), cifras ni nombres propios. No "
                "inventes nada.\n\n" + g
            )))
        combined = "\n\n".join(f"--- Resumen parcial {i} ---\n{s}"
                               for i, s in enumerate(condensed, 1))
    reduce_prompt = _build_summary_prompt(combined, focus, notes, template_name)
    reduce_prompt = (
        "Los siguientes son resumenes parciales de tramos consecutivos de una "
        "misma reunion. Unelos en UNA sola minuta coherente, sin repetir, "
        "siguiendo el formato pedido abajo.\n\n" + reduce_prompt
    )
    return generate(reduce_prompt)


def generate_summary(transcript: str, focus: str = None, notes: str = None,
                     template_name: str = None) -> str:
    """Generate a meeting summary/minutes."""
    provider = _provider()
    if len(transcript or "") <= _summary_budget():
        return strip_ai_filler(provider.generate(
            _build_summary_prompt(transcript, focus, notes, template_name)))
    return strip_ai_filler(_map_reduce_summary(transcript, focus, notes, template_name, provider.generate))


async def generate_summary_async(transcript: str, focus: str = None, notes: str = None,
                                 template_name: str = None) -> str:
    provider = _provider()
    if len(transcript or "") <= _summary_budget():
        return strip_ai_filler(await provider.generate_async(
            _build_summary_prompt(transcript, focus, notes, template_name)
        ))
    # Map-reduce en un worker thread para no bloquear el event loop; cada
    # llamada al proveedor corre en su propio loop efimero via asyncio.run.
    import asyncio

    return strip_ai_filler(await asyncio.to_thread(
        _map_reduce_summary, transcript, focus, notes, template_name,
        lambda prompt: asyncio.run(provider.generate_async(prompt)),
    ))


TITLE_PROMPT = (
    "Genera el titulo de una reunion de trabajo a partir de su minuta y del "
    "contexto. Reglas:\n"
    "- Maximo 8 palabras, en espanol.\n"
    "- Debe decir DE QUE trato la reunion en conjunto (el tema principal o la "
    "decision central), no lo primero que se hablo ni la charla de arranque "
    "(clima, saludos, problemas de audio).\n"
    "- Si se sabe con quien fue (persona, empresa, cliente o proyecto), "
    "incluyelo: ayuda a encontrar la reunion despues.\n"
    "- Devuelve SOLO el titulo, sin comillas, sin punto final.\n\n"
    "{context}"
)


def _title_context(transcript: str, summary: str = None, focus: str = None,
                   notes: str = None) -> str:
    parts = []
    if focus:
        parts.append(f"Proposito declarado de la reunion: {focus}")
    if notes and notes.strip():
        parts.append("Notas del usuario:\n" + notes.strip()[:1500])
    if summary and summary.strip():
        parts.append("Minuta:\n" + summary.strip()[:4000])
    else:
        # Sin minuta: muestra del inicio, el medio y el final, no solo el
        # arranque de la conversacion.
        t = transcript or ""
        if len(t) <= 3000:
            sample = t
        else:
            mid = len(t) // 2
            sample = (t[:1000] + "\n[...]\n" + t[mid - 500: mid + 500]
                      + "\n[...]\n" + t[-1000:])
        parts.append("Fragmentos de la transcripcion:\n" + sample)
    return "\n\n".join(parts)


def _title_prompt(transcript: str, summary=None, focus=None, notes=None) -> str:
    context = _title_context(transcript, summary, focus, notes)
    template = config.get_prompt("title")
    if template and "{context}" in template:
        return template.replace("{context}", context)
    if template and "{transcript}" in template and not summary:
        return template.replace("{transcript}", context)
    return TITLE_PROMPT.replace("{context}", context)


def _clean_title(raw: str) -> str:
    text = (raw or "").strip()
    title = text.splitlines()[0] if text else ""
    for _ in range(2):
        title = title.strip().strip().strip("\"'`*#").strip().rstrip(".")
    return title[:120]


def generate_title(transcript: str, summary: str = None, focus: str = None,
                   notes: str = None) -> str:
    """Titulo corto de una reunion. Usa la minuta si existe (mejor que los
    primeros 500 chars, que suelen ser la charla de arranque)."""
    raw = _cheap_call(_provider().generate, _title_prompt(transcript, summary, focus, notes))
    return _clean_title(raw) or "Reunion"


async def generate_title_async(transcript: str, summary: str = None, focus: str = None,
                               notes: str = None) -> str:
    raw = await _provider().generate_async(_title_prompt(transcript, summary, focus, notes))
    return _clean_title(raw) or "Reunion"


def list_models() -> list[str]:
    """List available models for the active provider."""
    return _provider().list_models()


async def list_models_async() -> list[str]:
    return await _provider().list_models_async()


def warmup_model(keep_alive: str = "-1") -> bool:
    """Precarga el modelo del proveedor activo (solo hace algo real para
    Ollama local; en la nube es un no-op que devuelve True)."""
    return _provider().warmup()


def start_warmup_retry_thread():
    """Arranca el keep-alive periodico del proveedor activo (no-op en la
    nube)."""
    _provider().start_warmup_retry_thread()


def check_health() -> dict:
    """Para el panel 'Estado del sistema'. Reemplaza el chequeo que antes
    vivia hardcodeado en web/api.py (duplicaba list_models_async() con
    `requests` en vez de httpx) - ahora es provider-aware de verdad."""
    return _provider().check_health()
