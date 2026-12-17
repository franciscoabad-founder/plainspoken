"""
Plainspoken - Central configuration.
All settings with defaults, overridable via settings.json.
"""

import json
import os
import re
import shutil
import threading
from pathlib import Path

BASE_DIR = Path(__file__).parent.resolve()
SETTINGS_FILE = BASE_DIR / "settings.json"
DB_PATH = BASE_DIR / "db" / "flow.db"
PROMPTS_DIR = BASE_DIR / "prompts"
RECORDINGS_DIR = BASE_DIR / "recordings"

_DEFAULTS = {
    "whisper_model": "large-v3-turbo",
    "whisper_device": "auto",
    "whisper_compute_type": "auto",
    "ollama_model": "gemma3:4b",
    "ollama_url": "http://localhost:11434",
    "hotkey": "ctrl+alt",
    "cleanup_enabled": False,
    "cleanup_before_paste": False,
    # Modelo del dictado (vacio = el del proveedor). Groq qwen3.8-27b con
    # reasoning_effort=none limpia en ~0.5 s (medido 17-oct-2026).
    "dictation_llm_model": "",
    # Modelo chico para las partes mecanicas de la minuta con el proveedor
    # chatgpt (resumenes parciales, condensado y titulo). Vacio = el mismo.
    "meeting_cheap_model": "gpt-5.6-luna",
    "chatgpt_reasoning_effort": "low",
    # Pedazos de audio que se mandan a Groq a la vez al transcribir una
    # reunion larga (antes 1: una reunion de 2 h tardaba ~12 min solo en STT).
    "stt_parallel_chunks": 3,
    "dictation_reasoning_effort": "",
    # Tope duro del limpiado pre-pegado: si el LLM tarda mas, se pega el texto
    # de Whisper (como Wispr Flow: nunca frenar el dictado por el LLM).
    "cleanup_timeout_seconds": 1.5,
    # Tope duro de duracion de un dictado (segundos): evita grabaciones de horas
    # por una tecla pegada. Lo lee app/dictation.py.
    "dictation_max_seconds": 600,
    "voice_commands_enabled": True,
    "watch_folder": "",
    "web_port": 5000,
    # Interfaz de red del servidor web. "127.0.0.1" (default) = solo esta
    # maquina, que es lo seguro: la API no tiene autenticacion. Ponelo en
    # "0.0.0.0" SOLO si querer entrar desde otro dispositivo de tu red o via
    # VPN/Tailscale, entendiendo que cualquiera que alcance ese puerto tiene
    # acceso total sin password.
    "web_host": "127.0.0.1",
    # Origenes extra (ej. "http://100.x.y.z:5000") que pueden hacer POST/PUT/DELETE
    # a la API. Por default solo localhost/127.0.0.1 en web_port.
    "web_allowed_origins": [],
    "language": "es",
    # Dictado: "auto" respeta el idioma en que hablas (espanol, ingles o
    # mezclado). Si la deteccion elige otro idioma, se reintenta con "language".
    "dictation_language": "auto",
    "dictation_languages": ["es", "en"],
    # ElevenLabs en tiempo real: pista de idioma cuando dictation_language es
    # "auto". No traduce el ingles; evita que salte a frances/polaco/portugues.
    "elevenlabs_language_hint": "es",
    # Sync opt-in a un "brain"/base de conocimiento propia via webhook (n8n u
    # otro). Vacio = no manda nada, que es el default correcto para un repo
    # publico: esta URL no puede traer pegado el webhook personal de nadie.
    "brain_webhook_url": "",
    "hands_free_hotkey": "ctrl+alt+space",
    "brain_note_hotkey": "ctrl+alt+n",
    "brain_note_webhook_url": "",
    "private_hotkey": "ctrl+alt+p",
    # Preview en vivo del dictado en el overlay (re-transcribe el buffer cada
    # ~2s mientras grabas). Costo: inferencias extra en GPU durante la grabacion.
    "streaming_preview_enabled": False,
    # Aprendizaje en vivo: tras pegar, observa via UI Automation si corriges
    # el texto en la app destino y aprende la correccion (requiere pywinauto).
    "live_learning_enabled": False,
    # Descarga el modelo de Whisper tras N minutos sin usarlo para devolver
    # GPU/RAM. 0 = nunca descargar (default). Al volver a dictar se recarga
    # solo; el primer dictado tras la descarga espera esa recarga.
    "whisper_idle_unload_minutes": 0,
    # Watchdog del listener de teclado. NO es una feature experimental como las
    # de mas abajo: es recuperacion de un fallo real y por eso viene encendido.
    # Windows puede soltar el low-level hook por su cuenta (suspension, reinicio
    # de Windows Update, cambio de sesion) sin que el thread de pynput se
    # entere, y el dictado queda muerto en silencio hasta reiniciar Plainspoken.
    # Ver dictation.start_listener_watchdog_thread().
    "dictation_watchdog_enabled": True,
    "dictation_watchdog_interval_seconds": 120,
    "dictation_backup_mic_name": "",
    "dictation_audio_stall_seconds": 2.5,
    "dictation_auto_restart_enabled": True,
    # Prompts de cleanup por aplicacion: lista de reglas
    # [{"match": "gmail", "prompt": "cleanup_formal"}]. "match" es substring
    # (case-insensitive) del titulo de la ventana activa; "prompt" es el nombre
    # de un archivo en prompts/ (sin .txt). Si ninguna regla aplica se usa
    # el prompt "cleanup" normal.
    "app_prompt_rules": [],
    # Grabacion de reuniones: tope de duracion por defecto (segundos). None = sin limite.
    "recording_max_duration_seconds": None,
    # Ultimas etiquetas usadas para los canales mic/sistema, para precargar
    # el modal de "nueva reunion" la proxima vez.
    "recording_last_mic_label": "Yo",
    "recording_last_system_label": "them",
    # Ultimos dispositivos elegidos en el modal ("" = default del sistema).
    # El mic se guarda por nombre WASAPI (los indices cambian entre boots),
    # el parlante por id de soundcard.
    "recording_last_mic_device": "",
    "recording_last_system_device": "",

    # --- Proveedores STT/LLM (local por default; nube es opt-in) -----------
    # "local" = faster-whisper en GPU/CPU propia. "groq" = API de Groq
    # (Whisper compatible con OpenAI), para gente sin GPU. Ver app/stt/.
    "stt_provider": "local",
    # "local" = Ollama. "anthropic" | "openai" | "groq" | "openrouter" = API en la nube.
    # "chatgpt" = plan ChatGPT del usuario (Sign in with ChatGPT).
    # Ver app/llm/. llm_provider aplica por default a reuniones y como fallback general.
    "llm_provider": "local",
    # Proveedor especifico para dictado (cleanup/PTT). Vacio = usa llm_provider.
    "dictation_llm_provider": "",
    # API keys de los proveedores en la nube. Vacias = proveedor no
    # utilizable (se avisa con un error claro, nunca se manda nada sin key).
    "groq_api_key": "",
    # STT en streaming del dictado (app/stt/elevenlabs_realtime.py): "default"
    # = Groq/local de siempre; "elevenlabs_realtime" = audio por websocket
    # mientras se habla (el modo privado nunca lo usa). Con cualquier falla
    # cae al camino default sobre el WAV grabado.
    "dictation_stt_provider": "default",
    "elevenlabs_api_key": "",
    "elevenlabs_realtime_model": "scribe_v2_realtime",
    "elevenlabs_finish_timeout_seconds": 2.0,
    # Detector de voz Silero del dictado (app/stt/vad.py): sin voz no se
    # transcribe ni se pega; con voz se recorta el silencio antes de Groq.
    # Si Silero falla se vuelve al filtro por volumen (hallucination.py).
    "vad_enabled": True,
    "vad_threshold": 0.3,
    # Tecla que cancela la grabacion en curso (descarta el audio). "" la
    # desactiva. pynput no la suprime: tambien le llega a la app activa.
    "cancel_key": "esc",
    # Compuerta anti-eco: silencia el mic de la reunion mientras la otra parte
    # habla (app/bleed_gate.py). Evita que su voz salga duplicada como tuya.
    "meeting_bleed_gate_enabled": True,
    "openai_api_key": "",
    "anthropic_api_key": "",
    "openrouter_api_key": "",
    # Overrides opcionales del modelo por proveedor en la nube. Vacio = usa
    # el default razonable de cada uno (ver app/stt/cloud_groq.py y
    # app/llm/cloud.py).
    "groq_stt_model": "",
    "groq_llm_model": "",
    "openai_llm_model": "",
    "anthropic_llm_model": "",
    "openrouter_llm_model": "",
    # "chatgpt" usa el plan ChatGPT del usuario via Sign in with ChatGPT (sin
    # API key; tokens en %APPDATA%\Plainspoken, ver app/llm/chatgpt_auth.py).
    # Modelo vacio = el primero que lista /v1/models para la cuenta.
    "chatgpt_llm_model": "",
    # Si ChatGPT falla sin remedio (sin login, 401/403/429), cae a este
    # proveedor si tiene key. "" o "none" = sin fallback.
    "chatgpt_fallback_provider": "groq",
    # Posicion persistida del overlay de dictado (None/0 = centrado inferior default)
    "overlay_x": None,
    "overlay_y": None,
}


# Serializa guardados de settings.json (hay varios threads que llaman update()).
_save_lock = threading.RLock()


def _bak_path() -> Path:
    return SETTINGS_FILE.with_name(SETTINGS_FILE.name + ".bak")


def _read_settings_file(path: Path) -> dict:
    """Lee y valida un JSON de settings. Lanza si esta vacio, corrupto o no es dict."""
    with open(path, "r", encoding="utf-8") as f:
        stored = json.load(f)
    if not isinstance(stored, dict):
        raise ValueError(f"{path.name} no contiene un objeto JSON")
    return stored


def _load() -> dict:
    if not SETTINGS_FILE.exists():
        return dict(_DEFAULTS)
    try:
        return {**_DEFAULTS, **_read_settings_file(SETTINGS_FILE)}
    except Exception as e:
        print(f"[Config] !!! settings.json CORRUPTO o ilegible ({e}). "
              f"Intentando recuperar desde {_bak_path().name}")
    bak = _bak_path()
    try:
        stored = _read_settings_file(bak)
    except Exception as e:
        print(f"[Config] !!! Tampoco se pudo leer {bak.name} ({e}). "
              f"Arrancando con valores por defecto (las claves/ajustes NO se aplican)")
        return dict(_DEFAULTS)
    try:
        # Conserva el archivo roto para inspeccion y restaura el respaldo.
        shutil.copyfile(SETTINGS_FILE, SETTINGS_FILE.with_name(SETTINGS_FILE.name + ".corrupt"))
        shutil.copyfile(bak, SETTINGS_FILE)
    except OSError as e:
        print(f"[Config] No se pudo restaurar settings.json desde el respaldo: {e}")
    print("[Config] settings.json restaurado desde el respaldo .bak")
    return {**_DEFAULTS, **stored}


def _save(data: dict):
    """Escritura atomica: temp + os.replace, y copia .bak del ultimo estado bueno."""
    with _save_lock:
        tmp = SETTINGS_FILE.with_name(SETTINGS_FILE.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, SETTINGS_FILE)
        try:
            bak_tmp = _bak_path().with_name(_bak_path().name + ".tmp")
            shutil.copyfile(SETTINGS_FILE, bak_tmp)
            os.replace(bak_tmp, _bak_path())
        except OSError as e:
            print(f"[Config] No se pudo escribir el respaldo de settings: {e}")


_cache: dict | None = None


def get(key: str):
    global _cache
    if _cache is None:
        _cache = _load()
    return _cache.get(key, _DEFAULTS.get(key))


def get_webhook_secret() -> str:
    """Lee el secreto local del webhook sin guardarlo en settings.json.

    La tarea programada de Windows puede arrancar con un bloque de entorno
    anterior al del usuario. En ese caso se lee el mismo valor desde
    ``HKCU\\Environment``, que es donde Windows persiste las variables de
    entorno de usuario. No hay fallback a archivos ni a valores en el repo.
    """
    secret = os.environ.get("FLOW_WEBHOOK_SECRET", "").strip()
    if secret:
        return secret

    if os.name != "nt":
        return ""

    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            value, _ = winreg.QueryValueEx(key, "FLOW_WEBHOOK_SECRET")
        return str(value).strip()
    except (FileNotFoundError, OSError):
        return ""


def get_all() -> dict:
    global _cache
    if _cache is None:
        _cache = _load()
    return dict(_cache)


def update(updates: dict):
    global _cache
    with _save_lock:
        if _cache is None:
            _cache = _load()
        _cache.update(updates)
        _save(_cache)


def reload():
    global _cache
    _cache = _load()


def resolve_watch_folder() -> str:
    folder = get("watch_folder")
    if folder:
        return folder
    # Default: OneDrive/Recordings or ~/Recordings
    onedrive = Path.home() / "OneDrive" / "Recordings"
    if onedrive.exists():
        return str(onedrive)
    fallback = RECORDINGS_DIR
    fallback.mkdir(parents=True, exist_ok=True)
    return str(fallback)


def resolve_cleanup_prompt(app_target: str) -> str:
    """Return the cleanup prompt name for the active window title, based on
    app_prompt_rules. Falls back to the default 'cleanup' prompt."""
    try:
        rules = get("app_prompt_rules") or []
        title = (app_target or "").lower()
        for rule in rules:
            match = str(rule.get("match", "")).lower()
            prompt = rule.get("prompt")
            if match and prompt and match in title:
                return prompt
    except Exception:
        pass
    return "cleanup"


def get_prompt(name: str) -> str:
    """Load a prompt template from prompts/ directory. Solo nombres simples
    (sin separadores ni ..): el nombre puede venir de la API."""
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        return ""
    path = PROMPTS_DIR / f"{name}.txt"
    try:
        if path.resolve().parent != PROMPTS_DIR.resolve():
            return ""
    except OSError:
        return ""
    if path.exists():
        return path.read_text(encoding="utf-8")
    return ""


# Nombres bonitos para las plantillas que trae Plainspoken de fabrica. Cualquier
# minuta_*.txt que agregue el usuario aparece con su nombre derivado del slug.
_TEMPLATE_LABELS = {
    "minuta": "Minuta ejecutiva",
    "minuta_1a1": "1 a 1",
    "minuta_cliente": "Cliente / Discovery",
    "minuta_standup": "Stand-up",
}


def list_summary_templates() -> list[dict]:
    """Plantillas de minuta disponibles: prompts/minuta.txt + minuta_*.txt.
    Devuelve [{name, label}], con "minuta" siempre primero."""
    templates = []
    if (PROMPTS_DIR / "minuta.txt").exists():
        templates.append({"name": "minuta", "label": _TEMPLATE_LABELS["minuta"]})
    try:
        for path in sorted(PROMPTS_DIR.glob("minuta_*.txt")):
            name = path.stem
            label = _TEMPLATE_LABELS.get(name, name.replace("minuta_", "").replace("_", " ").capitalize())
            templates.append({"name": name, "label": label})
    except Exception:
        pass
    return templates
