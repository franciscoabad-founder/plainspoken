# Plainspoken: Voice Productivity Suite

## Que es

Suite de productividad por voz 100% local para Windows. Tres componentes principales:
1. **Dictado push-to-talk** (Ctrl+Alt): graba, transcribe con Whisper, pega en la ventana activa
2. **Web app** (localhost:5000): Inbox de dictados, Reuniones con minutas, Notas, Vocabulario, Settings
3. **Watcher de carpeta** (OneDrive/Recordings): procesa grabaciones del celular automaticamente

## Stack

- **Transcripcion**: faster-whisper (large-v3-turbo) con CUDA en RTX 3060
- **LLM local**: Ollama + Gemma 3 4B (minutas, cleanup, titulos)
- **Backend**: FastAPI + uvicorn en localhost:5000
- **Frontend**: HTML + JS vanilla + Tailwind CDN (sin React)
- **DB**: SQLite via SQLAlchemy (db/flow.db)
- **Overlay**: customtkinter (3 estados: grabando, transcribiendo, resultado)
- **Autostart**: Tarea Programada de Windows "Plainspoken" via setup_autostart.ps1

## Estructura

```
run.py              # Entry point (arranca web + watcher + dictation)
run_silent.bat      # Launcher para tarea programada (pythonw.exe)
config.py           # Config central (settings.json)
settings.json       # Configuracion persistente
app/
  dictation.py      # Push-to-talk + overlay + tray
  live_transcript.py # Transcripcion en vivo de la reunion en curso
  db_backup.py       # Backup diario de flow.db
  whisper_service.py # faster-whisper (auto GPU/CPU)
  llm_service.py     # LLM: cleanup/minutas/titulos (Ollama o nube)
  vocabulary.py      # Sistema de vocabulario/correcciones
  recorder.py        # Grabacion reuniones (mic + WASAPI loopback)
  watcher.py         # Monitor carpeta OneDrive
  log_setup.py       # Logging a logs/flow.log
web/
  api.py             # FastAPI endpoints
  templates/index.html
  templates/meeting_window.html  # Ventana de notas de reunion (estilo Granola)
  static/js/app.js
db/
  models.py          # SQLAlchemy models
  flow.db            # Base de datos
prompts/             # Prompts editables (minuta.txt, cleanup.txt, title.txt)
logs/                # flow.log con rotacion diaria
```

## Reglas de desarrollo

### CUDA / DLLs NVIDIA
Los archivos `run.py`, `app/dictation.py`, `app/watcher.py`, y `app/whisper_service.py` tienen un bloque al inicio que registra las DLLs de NVIDIA via `os.add_dll_directory()` + `os.environ["PATH"]`. NO tocar este bloque. Si se crea un nuevo entry point que importe faster_whisper, debe tener el mismo bloque antes de cualquier import.

### API Response Format
El endpoint `GET /api/dictation/inbox` devuelve `{total, offset, limit, items}` (no un array plano). El frontend parsea esta estructura.

Endpoints de reunion nuevos: `GET /api/meetings/{id}/live` (estado + segmentos de
la transcripcion en vivo + notas), `PUT /api/meetings/{id}/notes` y su gemelo
`POST /api/meetings/{id}/notes-beacon` (autosave de notas),
`GET /api/meetings/templates` (plantillas de minuta) y `GET /meeting-window`
(HTML de la ventana de notas). `POST /api/meetings/{id}/regenerate-summary`
acepta `{"template": "..."}` y usa siempre `live_notes` como contexto.

Endpoints de grabacion: `GET /api/meetings/recording-options` (incluye `mics`/`speakers` enumerados y ultima seleccion), `POST /api/meetings/start-recording` (acepta `mic_device_name` y `system_device_id`, None = default), `GET /api/meetings/recording-status` (incluye `active_meeting_id`, `channels` con salud por canal, y `stop_reason`; el frontend lo usa para restaurar el banner tras un F5). `GET /api/system/health` reporta Whisper/Ollama/audio para el panel "Estado del sistema" en Settings.

### Vocabulario
La tabla `vocabulary` trae entradas de EJEMPLO (Acme Corp, Contoso, etc. - reemplazalas por las tuyas) marcadas como `protected=True`. El pipeline de transcripcion es: Whisper -> vocabulary.apply_vocabulary() -> Gemma cleanup (opcional). Cuando el usuario edita un dictado en el inbox, el backend compara y aprende automaticamente.

### Watcher OneDrive
Carpeta: `C:\Users\<vos>\OneDrive\Recordings` (configurable). El watcher espera 3 segundos de estabilidad de tamano antes de procesar (por la sync de OneDrive). Al arrancar, marca archivos existentes como "ya vistos". Despues de procesar, renombra a `.processed.ext`.

### Recorder de reuniones (app/recorder.py)
- Cada canal (mic/sistema) escribe su audio a un WAV en `recordings/inflight/` cada ~1s (no vive en RAM). Al arrancar, `_cleanup_stuck_recordings()` en web/api.py recupera ese audio con `recorder.recover_inflight()` y reprocesa la reunion huerfana (stop_reason="crash_recovered"); solo si no hay inflight la marca como error.
- Seleccion de dispositivos: el modal manda `mic_device_name` (nombre WASAPI, los indices cambian entre boots) y `system_device_id` (id de soundcard). `list_devices()` enumera; None = default del sistema.
- Si un canal muere a mitad de grabacion (mic desconectado, BT apagado), el otro sigue; el canal muerto reintenta reconexion (al elegido y luego al default) y el hueco se rellena con silencio para mantener alineado el estereo. Solo si TODOS los canales activos llevan >30s muertos se auto-detiene (reason "audio_error"). El gap inicial del canal sistema (~0.5-1.5s de setup del thread) tambien se rellena: NO quitar los `fill_gap_to_now`.
- COM: `_loopback_capture` hace `CoInitializeEx` por thread. soundcard solo inicializa COM en el thread que lo importa; sin esto la SEGUNDA reunion de la sesion muere con 0x800401f0.
- Los threads (monitor/flusher/loopback) llevan un generation counter (`_still_mine(gen)`) para que threads de una grabacion vieja no adopten la siguiente.
- `stop()` devuelve dict `{path, duration, channels, mic_seconds, system_seconds, stop_reason, channel_errors}` o None; nunca lanza. Si el mix final falla (disco/RAM), preserva los inflight para el proximo arranque. El mix es por chunks de 1 min (reuniones de horas no entran en RAM) y rellena con ceros el canal corto.
- `stop_reason` en Meeting: manual, silence, max_duration, audio_error, crash_recovered, crash.

### Ventana de notas de reunion (estilo Granola)
Al iniciar una reunion se abre `GET /meeting-window?id=<meeting_id>` en una ventana
aparte (checkbox "Abrir ventana de notas" en el modal, boton "Abrir notas" en el
banner, "Abrir en ventana" en el detalle). Arriba: titulo + editor de notas con
autosave cada 700ms a `PUT /api/meetings/{id}` (`live_notes`). Abajo, anclado:
panel de transcripcion en vivo que hace polling a `GET /api/meetings/{id}/live`
cada 2s.

Como se abre: el frontend llama `POST /api/meetings/{id}/open-window`, que crea
una ventana NATIVA de pywebview (`app/desktop_window.py`) dentro del mismo
proceso de Plainspoken. Si devuelve `{"opened": false}` no hay GUI en ese proceso (Plainspoken
headless, o abierto desde Chrome o desde el celular via Tailscale) y recien ahi
el JS cae a `window.open`. Ver la seccion "App de escritorio" mas abajo.

- El titulo solo se manda al backend si el usuario lo edito (`titleDirty`). Sin
  ese guard, la ventana pisaria con "Grabando..." el titulo que genera el LLM al
  terminar. Por lo mismo, `_process_meeting_recording` solo autogenera titulo si
  el actual sigue siendo un placeholder (grabando/procesando/recuperando).
- `beforeunload` manda un `navigator.sendBeacon` a `POST /api/meetings/{id}/notes-beacon`
  (gemelo del PUT: sendBeacon solo hace POST). Sin eso, cerrar la ventana justo
  despues de escribir pierde el ultimo parrafo.
- El panel se minimiza con `style.height`; el div de la transcripcion necesita
  `min-h-0` o el item flex no baja de su contenido y el panel no colapsa.
- Al quedar la reunion `settled` (ni grabando ni procesando) corre una sola vez
  `applyFinishedLayout()`: colapsa el panel, saca el `flex-1` del textarea y
  deja la minuta arriba. `panelUserOverride` evita volver a cerrarle el panel
  al usuario si el lo abrio a mano.
- El polling se detiene con `stopPolling()` al quedar settled o ante un 404.

### Errores del LLM hacia el frontend
`POST /api/meetings/{id}/regenerate-summary` atrapa la excepcion de Ollama y
devuelve `HTTPException(503, detail=...)`. NO dejar que la excepcion salga como
un 500 crudo de Starlette: el navegador recibe el status pero nunca termina de
leer el body, el `await res.json()` del frontend queda colgado para siempre y el
boton "Regenerar" se muere en "Generando...". Test: `tests/test_regenerate_summary_errors.py`.

### Markdown y escapado (web/static/js/format.js)
`esc()`, `renderMarkdown()` y `confirmDialog()` viven ahi, compartidos por
`index.html` y `meeting_window.html` (antes estaban duplicados y divergiendo).
El render es por bloques: la version vieja hacia replace() sueltos y metia un
`<br>` entre cada `</li>` y el `<li>` siguiente, y no escapaba la entrada (que
viene de un LLM). `confirmDialog()` es propio y no `window.confirm` porque
dentro de la ventana pywebview los dialogos nativos no son confiables.

### Transcripcion en vivo (app/live_transcript.py)
- El recorder tiene un "tap": con `set_live_tap(True)`, cada `push()` deja una
  copia de los frames en `_Channel.live_pending`, que `drain_live()` vacia.
  Techo de 5 min por canal (`LIVE_TAP_MAX_SAMPLES`) por si el consumidor muere.
- El worker drena cada 2s, junta chunks de 20s por canal y los manda a
  `whisper_service.transcribe_array()` con beam_size=1. Los chunks por debajo de
  `SILENCE_RMS` no se mandan (Whisper alucinaria "gracias por ver el video").
- El modelo se comparte con el dictado, por eso `get_model()` usa
  `num_workers=2`: con el default (1) las dos transcripciones concurrentes no
  son seguras. NO bajarlo.
- Los segmentos se persisten en `Meeting.live_transcript` (sobreviven F5/crash)
  y sirven de fallback si la transcripcion final sale vacia.
- El worker lleva la generacion del recorder: si empieza otra grabacion, sale
  en vez de adoptarla. `_stop_recorder_and_live()` detiene el live ANTES que el
  recorder, para que alcance a hacer su flush final antes del reset de canales.

### Minutas: plantillas y notas
`prompts/minuta.txt` es la default; cualquier `prompts/minuta_*.txt` aparece como
plantilla elegible (`GET /api/meetings/templates`, `config.list_summary_templates()`).
`llm_service._build_summary_prompt()` soporta `{transcript}`, `{focus}` y
`{notes}`; si la plantilla no declara `{focus}`/`{notes}` pero hay contenido, se
anexa al final en vez de perderse (asi las plantillas viejas siguen sirviendo).
Las notas escritas a mano mandan sobre el transcript: el prompt le dice al modelo
que las use de esqueleto.

### Loopback (audio del sistema)
El recorder usa WASAPI loopback via la libreria `soundcard`. Se parcheo `mediafoundation.py` de soundcard (linea ~761): `numpy.frombuffer(...)` debe terminar en `.copy()`, porque frombuffer devuelve un array read-only y cuando el dispositivo manda un buffer con flag AUDCLNT_BUFFERFLAGS_SILENT (tipico de audifonos Bluetooth LE), la linea `chunk[:] = 0` crashea con "assignment destination is read-only" y mata el canal de sistema. Si se actualiza soundcard via pip, hay que re-aplicar el patch.

### Clipboard preserve / pegado
El pegado vive en `app/paste_service.py` (`paste_text()`): snapshot del clipboard + `GetClipboardSequenceNumber` para restaurar SOLO si nadie mas toco el clipboard durante el pegado, con fallback a SendInput Unicode si el camino clipboard falla. No sobreescribir este flujo: el usuario puede estar dictando mientras tiene otras cosas copiadas listas para pegar.

### Hotwords
`whisper_service` inyecta los terminos confirmados de la tabla `vocabulary` como `hotwords` de faster-whisper (via `vocabulary.get_hotwords()`, cache 60s). El warmup NO lleva hotwords.

### Features opt-in (default false en settings.json)
- `streaming_preview_enabled`: preview en vivo en el overlay (`_preview_loop` en dictation.py, serializado con la transcripcion final via `_asr_lock`).
- `live_learning_enabled`: `app/live_learning.py` observa via UIA (pywinauto) si el usuario corrige el texto pegado y aprende con `learn_from_edit()`.
- `app_prompt_rules`: prompts de cleanup por app (`config.resolve_cleanup_prompt`).

### Estado del modelo y reset de dictado
`whisper_service` tiene una maquina de estado explicita: `is_model_ready()`,
`get_state()` (ready/loading/error/idle_seconds), `ensure_model_async()` (carga
en background, idempotente), `wait_until_ready()` y `unload_model()`. Regla: NADA
debe dejar el modelo descargado sin llamar despues a `ensure_model_async()` —
`reload_model()` solo lo suelta, y sin ese kick el guard del push-to-talk
(`_start_ptt_delayed`) descarta cada pulsacion y el dictado queda muerto hasta
reiniciar el proceso. Ese fue un bug real (cambiar el modelo en Settings mataba
el dictado).

`dictation.reset_dictation()` recrea el listener de pynput (Windows puede soltar
el low-level hook sin que el objeto Listener muera), limpia grabaciones colgadas
y vuelve a dejar modelo y stream de mic listos. Se expone en `POST
/api/dictation/reset` y en el boton "Reiniciar dictado" de Settings; el estado
vive en `GET /api/dictation/status` y en `/api/system/health`.

`listener_alive` (de `listener.running`) es optimista: se pone en True al
arrancar el thread y pynput nunca lo limpia solo, asi que sigue en True aunque
Windows le haya soltado el hook por su cuenta (LowLevelHooksTimeout, cambios de
sesion) - el caso real que motivo este boton. Por eso `reset_dictation()`
tambien llama a `_verify_listener()`: inyecta F24 (tecla que nada usa) con
`keyboard.Controller()` y confirma con un poll corto que on_press/on_release
de verdad se disparan. El resultado queda en `listener_verified` /
`listener_verified_seconds_ago` (None = nunca se verifico en este proceso). El
`ok` del endpoint depende de `listener_verified`, no de `listener_alive`. El
listener viejo tambien se joinea (best-effort, timeout 1s) antes de crear el
nuevo, para no dejar dos hooks compitiendo si el thread viejo quedo trabado.

**Watchdog del listener** (`start_listener_watchdog_thread`, ON por default):
cada `dictation_watchdog_interval_seconds` (120s) corre `_watchdog_tick()`, que
recrea el dictado solo si el hook dejo de responder. NO es una feature
experimental como las opt-in de abajo: es recuperacion de un fallo real. Causa
verificada en una maquina real el 2026-08-15 con el Visor de Eventos de Windows: a
las 03:03 un reinicio de Windows Update hizo que pythonw.exe vetara el apagado
(evento 10001 de Winsrv), el sistema entro y salio de suspension en 6 segundos
(`SetSuspendState`, "Sleep Reason: Application API"), y el hook quedo sordo sin
excepcion ni cambio en `listener.running`; el log no registro un dictado mas
hasta que el proceso se reinicio 41 minutos despues.

El tick NO inyecta la tecla de prueba si hay una grabacion en curso (romperia
el combo que el usuario mantiene) ni si hubo eventos de teclado hace menos de
`WATCHDOG_RECENT_KEY_WINDOW` (90s): si tecleaste hace poco el hook esta vivo
por definicion. Asi el F24 solo se inyecta en ratos de inactividad, que es
justo cuando ocurre la falla. Estado en `watchdog_*` de `dictation_status()`.

Si el usuario presiona el hotkey con el modelo sin cargar, el primer intento
avisa y dispara la carga; insistir dentro de `FORCE_RECORD_WINDOW` (6s) graba
igual y la transcripcion espera al modelo (el mic no necesita a Whisper).

`whisper_idle_unload_minutes` (default 0 = off) descarga el modelo tras N
minutos sin uso para liberar GPU/RAM.

### Warm-up al arranque
`run.py` precarga el modelo LLM con `keep_alive=-1` (`llm_service.start_warmup_retry_thread()`, reintenta 30s x20 y refresca cada 30 min). Whisper ya se precalienta en `dictation.main()`. El mic deja un stream preparado (`_prepare_stream`) para arranque instantaneo del PTT. `start_recording()` descarta ese stream si Windows cambio el mic default desde que se preparo (grabaria del dispositivo equivocado), y si no hay ningun mic disponible aborta limpio mostrando el error en el overlay en vez de reventar el handler del hotkey.

### Media auto-pause
`app/media_control.py` usa Windows SMTC via `winsdk` para pausar sesiones con estado Playing al presionar el hotkey y reanudarlas al soltar. Solo reanuda las que pausamos. Si `winsdk` no esta instalado, es no-op silencioso.

### App de escritorio (pywebview)
Plainspoken NO es solo una web app: `run.py` crea en el thread principal una ventana
pywebview ("Plainspoken") que carga `http://localhost:<web_port>`. Eso es la app que ve
el usuario, con su icono propio en la barra de tareas y sin barra de URL.

`app/desktop_window.py` abre la ventana de notas de reunion como una segunda
ventana nativa del mismo proceso. Dos reglas que no se tocan:
- **Una sola ventana de notas para todas las reuniones**: al abrir otra reunion se
  hace `load_url()` sobre la misma y `show()`. Nunca se llama `destroy()`.
- **Al cerrarla se oculta** (`closing` handler que devuelve False), igual que la
  ventana principal en run.py. Destruir una ventana de WebView2 con la app viva
  es el camino que borra el user data folder y tumba a Plainspoken (bug del 12 jul).

`mark_gui_running(True)` lo llama run.py justo antes de `webview.start()`; sin
eso `is_available()` es False y todo cae al navegador, que es lo correcto en
headless o cuando entras desde otra maquina.

### Backup de la DB
`app/db_backup.py` copia `db/flow.db` a `db/backups/flow-YYYY-MM-DD.db` al arrancar
y cada 24h, con `sqlite3.Connection.backup()` (copiar el archivo a mano durante un
write deja la DB corrupta). Retencion: 14 dias. `db/backups/` esta en .gitignore.

### Logging
Todos los print() se redirigen a `logs/flow.log` via log_setup.py. Rotacion diaria, 14 dias de retencion.
