# Plainspoken Changelog

## Unreleased

- **AI interviews** (sidebar: Entrevistas). A conversation about your own work that produces notes for your knowledge base and a Mermaid/JSON map of each process. Local first, answers can be marked sensitive, nothing is sent unless you press the button. See INTERVIEWS.md.

## Sin publicar - Instalador de un comando

- **Sin comillas de más en el dictado en tiempo real**: ElevenLabs Scribe realtime envolvía en comillas las palabras en inglés dentro de un dictado en español (el "deploy"). Ahora se quitan cuando envuelven 1 a 3 palabras sin puntuación de oración; se respetan las citas largas y cuando dijiste "comillas" o "quote" justo antes. Solo afecta a ese proveedor.
- **Instalación con una línea**: `irm https://raw.githubusercontent.com/franciscoabad-founder/plainspoken/main/install.ps1 | iex`. Sin permisos de administrador ni Python previo: baja uv (Astral), usa un Python 3.12 instalado o descarga uno, crea el entorno en `%LOCALAPPDATA%\Plainspoken`, instala los paquetes de PyPI, crea `settings.json`, acceso en el menú Inicio y arranque con Windows, y abre la app oculta. Volver a correrlo actualiza y conserva tus datos. `-WithLocalWhisper` agrega las librerías CUDA para la GPU.
- **`uninstall.ps1`**: quita la app, accesos directos y la tarea programada; conserva ajustes y base de datos salvo con `-Purge`.
- **Publicación automática**: `.github/workflows/release.yml` arma `plainspoken.zip` y lo sube con `install.ps1` a un GitHub Release al crear un tag `v*`; `.github/workflows/pages.yml` publica `site/` en GitHub Pages (funciona cuando el repo sea público).

## v13.0 (2026-12-16) - Dictado en tiempo real, reuniones sin eco y kit de lanzamiento

Resumen de lo que cambió desde septiembre:

- **Dictado en tiempo real con ElevenLabs Scribe (opcional)**: el audio se manda mientras hablas y el texto llega 0,2 a 0,5 s después de soltar la tecla. Necesita tu propia `elevenlabs_api_key`; sin clave el dictado usa Groq o el modelo local como siempre.
- **Dictado más rápido y fiable**: la parada de la grabación ya no corre en el hook de teclado, limpieza previa al pegado en un solo intento con enfriamiento tras un 429, cliente HTTP compartido y precalentado, pista de idioma, detector de alucinaciones en silencio ("Gracias." inventados), mejoras de pegado tomadas de Handy.
- **Reuniones sin eco**: cancelación de eco WebRTC AEC3 con desfase por tramos, separación de hablantes local (sherpa-onnx), unión de canales que borra del micrófono lo que ya dijo el sistema. Todo opcional: si faltan `livekit`, `sherpa-onnx` o `rapidfuzz`, Plainspoken arranca igual.
- **Proveedor "chatgpt"**: minutas con tu plan de ChatGPT sin API key, con respaldo a Groq.
- **Arranque y recuperación**: el rescate de reuniones huérfanas espera 90 s para no frenar el dictado; endurecimiento de seguridad de la API; resiliencia de config y DB.
- **Kit open source**: README en inglés y español, página web en `site/`, manifiesto de exportación (`EXPORT_MANIFEST.md`) y contrato de dependencias opcionales.

## v12.3 (2026-08-16) - El dictado se recupera solo

- **Fix: el dictado se moría en silencio y solo se arreglaba reiniciando la PC.** Causa encontrada en el Visor de Eventos de Windows: el 15-ago a las 03:03 un reinicio automático de Windows Update hizo que Plainspoken vetara el apagado, el sistema entró y salió de suspensión en 6 segundos, y el hook de teclado quedó sordo — sin excepción, sin error, con `listener.running` todavía en True. El log de Plainspoken confirma el patrón: última dictada exitosa 02:31, después silencio total hasta que el proceso se reinició 41 minutos más tarde.
- **Watchdog automático del listener**: cada 2 minutos Plainspoken verifica que el hotkey de verdad responda (reusando la inyección de F24 del botón "Reiniciar dictado") y lo recrea solo si dejó de hacerlo. Ya no hay que notarlo, abrir Settings ni reiniciar la máquina.
- Es cuidadoso con cuándo verifica: **nunca** durante una grabación (rompería el combo que estás manteniendo) ni si tecleaste hace menos de 90 segundos (si tecleaste, el hook está vivo por definición). La tecla de prueba solo se inyecta en ratos de inactividad, que es exactamente cuando ocurre la falla.
- Silencioso mientras todo va bien; solo escribe al log cuando de verdad recupera algo. Estado visible en `GET /api/dictation/status` (`watchdog_enabled`, `watchdog_recoveries`, `watchdog_last_check_seconds_ago`).
- Se puede apagar con `dictation_watchdog_enabled: false` y ajustar con `dictation_watchdog_interval_seconds`.
- 14 tests nuevos, más verificación contra un listener real de pynput con el hook realmente muerto y contra producción.

## v12.2 (2026-08-12) - "Reiniciar dictado" ahora verifica de verdad

- **Fix: el boton "Reiniciar dictado" podía decir "activo" sobre un listener sordo.** `listener_alive` solo mira si el thread de pynput sigue vivo, y ese flag se pone en True al arrancar y nunca se limpia solo. Windows puede soltar el low-level keyboard hook por su cuenta (timeout de callback, cambio de sesión) sin que el thread se entere, y en ese estado el panel seguía mostrando punto verde para un hotkey que no respondía a nada.
- Ahora `reset_dictation()` inyecta una pulsación de prueba (F24, que ninguna app ni combo de Plainspoken usa) y confirma que `on_press`/`on_release` realmente se disparan antes de reportar éxito. El resultado (`listener_verified`) es lo que decide el `ok` del botón, no `listener_alive`.
- El listener viejo también se espera (`join`, 1s de margen) antes de crear el nuevo, para no dejar dos hooks compitiendo si el thread anterior quedó trabado.
- El panel de Settings muestra "verificado hace Xs" cuando hay una verificación reciente, y en rojo si el último reset confirmó que el hook no responde.
- Verificado en vivo contra producción: `reset_dictation()` real, con el listener real, confirma la inyección en <100ms.

## v12.1 (2026-08-12) - Arreglos del QA

QA con Playwright (`webapp-testing`) y `gstack /qa-only` sobre una instancia aislada. 57 checks E2E + 85 tests de pytest.

- **Borrar una reunión ahora pide confirmación**, y nombra cuál. El botón vive en hover justo al lado de la fila clickeable y un roce se llevaba transcripción, minuta y notas sin deshacer. Igual para los dictados.
- **Al terminar la reunión, la minuta pasa al frente**: el panel de transcripción se colapsa solo, el editor de notas deja de comerse el alto libre y la minuta queda visible sin scrollear. Si abrís el panel a mano, no te lo vuelve a cerrar.
- **Fix: una minuta que falla ya no cuelga el botón**. La excepción de Ollama salía como un 500 crudo de Starlette cuyo body el navegador nunca terminaba de leer, así que el `await res.json()` del frontend quedaba esperando para siempre y "Regenerar" se moría en "Generando...". Ahora el endpoint devuelve 503 con `detail` y la ventana muestra el error.
- **El polling de la ventana se detiene** cuando la reunión terminó o la borraron, en vez de pedir cada 2s para siempre (eran ~1.800 requests por hora por ventana abierta).
- **Una reunión huérfana ya no se reporta como exitosa**: si quedó marcada como grabando pero el recorder no la tiene, dice "Grabación interrumpida" en gris, no "Reunión terminada" en verde.
- **Fix: las listas de la minuta salían con huecos enormes**. El render de Markdown metía un `<br>` entre cada `</li>` y el `<li>` siguiente. Reescrito por bloques en `web/static/js/format.js`, compartido por la app y la ventana, y ahora escapa la entrada (viene de un LLM).
- El selector de plantilla se ve como chip y no como `<select>` del sistema.

## v12 (2026-08-11) - Ventana de notas de reunión, estilo Granola

- **Ventana aparte para tomar notas** (`/meeting-window?id=N`): se abre sola al iniciar una reunión, como **ventana nativa de la app** (pywebview, sin barra de URL, con su ícono en la barra de tareas), no como popup del navegador. Arriba el editor de notas con autosave; abajo, anclado, el panel de transcripción en vivo. Se puede minimizar el panel, copiar la transcripción y detener la grabación desde ahí. Si entrás desde Chrome o desde el celular por Tailscale, donde no hay ventana nativa que abrir, cae solo a `window.open`.
- **Transcripción en vivo** (`app/live_transcript.py`): mientras grabás, Plainspoken transcribe chunks de ~20s por canal y los va mostrando con etiqueta de quién habló. No reemplaza la transcripción final (esa sigue siendo la pasada completa con beam_size=5 al detener), pero se persiste en `Meeting.live_transcript`: sobrevive un F5 y sirve de fallback si la final sale vacía.
- **Tus notas mandan sobre el transcript**: la minuta se genera con las notas que escribiste como esqueleto y prioridad, no solo con lo que el LLM decida resumir. También se editan desde el detalle de la reunión.
- **Plantillas de minuta**: `prompts/minuta.txt` más las nuevas `minuta_1a1.txt`, `minuta_cliente.txt` y `minuta_standup.txt`. Se elige en el modal de nueva reunión y se puede cambiar y regenerar después. Cualquier `minuta_*.txt` que agregues aparece solo en la lista.
- **El LLM ya no pisa el título que le pusiste** a la reunión: solo autogenera si sigue el placeholder.
- **Backup automático de la DB** (`app/db_backup.py`): copia diaria de `flow.db` a `db/backups/`, retención de 14 días, con la API de backup de SQLite (consistente aunque haya escrituras en curso).
- **API**: `GET /api/meetings/{id}/live`, `PUT /api/meetings/{id}/notes`, `POST /api/meetings/{id}/notes-beacon`, `POST /api/meetings/{id}/open-window`, `GET /api/meetings/templates`, `GET /meeting-window`. El sync al brain ahora manda también `notas`.
- **Whisper**: `num_workers=2` para que la transcripción en vivo y el dictado puedan correr a la vez sobre el mismo modelo.

## v11 (2026-07-28) - Reset de dictado desde la UI

- **Fix**: el push-to-talk podía quedar muerto hasta reiniciar Plainspoken entero, por dos causas distintas. (1) Durante el arranque, cada pulsación se descartaba hasta que Whisper terminaba de cargar y calentar: el 26/07 fueron 4m37s sin feedback visible. (2) `reload_model()` (cambio de modelo o device en Settings) soltaba el modelo y nadie volvía a cargarlo, porque el guard del PTT cortaba antes de llegar a `get_model()`.
- **Auto-recuperación**: `_warn_model_not_ready()` ahora pide la carga del modelo (`ensure_model_async()`), así el dictado se cura solo en vez de quedar esperando un reinicio.
- **Grabar igual**: si insistís con el hotkey dentro de 6s del aviso, Plainspoken graba aunque el modelo no esté listo (el micrófono no necesita a Whisper) y la transcripción espera a que cargue.
- **Botón "Reiniciar dictado"** en Settings -> Estado del sistema: recrea el listener de pynput, corta grabaciones colgadas y recarga Whisper sin cerrar la app. Nueva fila "Dictado" con el estado en vivo del listener.
- **API**: `GET /api/dictation/status`, `POST /api/dictation/reset`, y bloques `whisper`/`dictation` en `GET /api/system/health`.
- **Opt-in**: `whisper_idle_unload_minutes` (default 0) descarga el modelo tras N minutos sin usarlo para devolver GPU/RAM.
- **CI**: workflow de GitHub Actions que corre pytest en cada PR y push a main.

## v10 (2026-07-19) - Recorder de reuniones robusto

- Reescritura de `app/recorder.py`: buffer a disco en `recordings/inflight/`, crash recovery al arrancar, reconexión automática de canales caídos con relleno de silencio, selección de dispositivos por nombre WASAPI, y `stop_reason` por reunión.
- Panel "Estado del sistema" en Settings (Whisper / Ollama / audio).
- QA manual pendiente documentado en `QA_PENDIENTE.md`.

## v9 (2026-07-02) - Anti-alucinaciones + aprendizaje de borrados

- **Fix pegado triplicado**: mutex nativo de Windows en `run.py` para instancia única (había 3 procesos de Plainspoken con 3 listeners).
- **Anti-alucinaciones de Whisper**: gate de duración mínima, `condition_on_previous_text=False`, filtro por confianza de segmento, y colapso de repeticiones.
- **Aprendizaje de borrados**: `learn_from_edit()` aprende supresiones tras 2 borrados independientes.
- Locks anti-duplicado en watcher (por archivo) y brain sync (por meeting id).

## v8 (2026-06-23) - Integración con el Brain

- `app/brain_sync.py`: minutas de reuniones al webhook de n8n, con retry de arranque y periódico cada 3 min.
- Columna `synced_to_brain` visible en la UI de reuniones.
- `app/paste_service.py`: pegado con preservación de clipboard vía `GetClipboardSequenceNumber`.

## v7 (2026-04-11) - Clipboard preserve + media auto-pause

- **Clipboard preserve**: el dictado ya no sobreescribe el portapapeles. Se guarda el contenido previo, se pega el texto dictado, y 200ms despues se restaura lo que habia antes.
- **Media auto-pause**: al presionar el hotkey se pausan las sesiones de media que esten sonando (Spotify, YouTube, VLC, etc.) via Windows SMTC (winsdk). Al soltar, se reanudan solo las que pausamos.
- **Fix autostart**: `run.py` importaba `scan_existing` de `app/watcher.py` que ya no existe (se renombro a `mark_existing_as_seen` y se llama internamente desde `start_watcher`). Causaba `LastTaskResult=1` en la Tarea Programada.

## v6 (2026-04-11) - Bug Inbox + paginacion

- **Fix**: Inbox mostraba solo 2 de 7 dictados. Causa: servidor viejo en puerto 5000 servia codigo anterior.
- **API paginada**: `GET /api/dictation/inbox` ahora devuelve `{total, offset, limit, items}` con default limit=50.
- **Frontend**: boton "Cargar mas" para scroll incremental. Guard en `saveEditDictation` para evitar blur fantasma.

## v5 (2026-04-11) - OneDrive watcher + loopback WASAPI

- **Watcher OneDrive**: monitorea una carpeta configurable (default `C:\Users\<vos>\OneDrive\Recordings`). Espera estabilidad de archivo (3s) para sync de OneDrive. Ignora archivos temporales y `.processed.*`. Marca archivos existentes al arrancar. Renombra a `.processed.ext` al terminar.
- **Extensiones**: .m4a, .mp3, .wav, .ogg, .opus, .aac, .amr, .flac, .webm, .mp4.
- **Loopback WASAPI**: captura audio del sistema via soundcard (Speakers Realtek). Sin necesidad de Stereo Mix ni VB-Audio Cable. Patch de soundcard para numpy 2.x.
- **Recorder**: mezcla mic (Yeti) + loopback en un WAV mono 16kHz.

## v4 (2026-04-11) - Vocabulario + autostart robusto

- **Vocabulario personal**: tabla `vocabulary` con correcciones (wrong -> correct). Pipeline: Whisper -> vocab replace -> Gemma cleanup con contexto. entradas de ejemplo (personalizables).
- **Aprendizaje automatico**: cuando el usuario edita un dictado, el backend compara palabra por palabra y agrega al diccionario.
- **Edicion inline**: click en texto del Inbox para editar, Enter para guardar.
- **Seccion Vocabulario**: en la web app con CRUD completo.
- **Tarea Programada Windows**: reemplaza VBS. Restart on failure (3 intentos, 1 min). `run_silent.bat` con pythonw.exe.
- **Logging**: `logs/flow.log` con TimedRotatingFileHandler (diario, 14 dias).

## v3 (2026-04-11) - Inbox completo + overlay mejorado + CPU performance

- **Inbox siempre guarda**: cada dictado se guarda con was_pasted, app_target, duration_seconds, word_count.
- **Dashboard stats**: contadores de dictados, palabras, minutos hablados.
- **Overlay 3 estados**: grabando (dot rojo + timer), transcribiendo (spinner), resultado (texto + Copy).
- **CPU fix**: `cpu_threads=os.cpu_count()` para faster-whisper en CPU. ~20% mejora.

## v2 (2026-04-11) - Refactor a 100% local

- Eliminadas dependencias de Groq y Claude API.
- faster-whisper (large-v3-turbo) con auto-detect GPU/CPU.
- Ollama + Gemma 3 4B para cleanup, minutas, titulos.
- FastAPI web app con Inbox, Reuniones, Notas, Settings.
- Watcher de carpeta para grabaciones del celular.
- customtkinter overlay. Tray icon. Auto-start con Windows.
- SQLite para persistencia.

## v1 (2026-04-11) - Prototipo inicial

- Dictado push-to-talk con Groq Whisper API.
- Cleanup opcional con Claude API.
- Paste automatico via pyautogui.
- Tray icon basico.
