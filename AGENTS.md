# AGENTS.md - Plainspoken

Instrucciones para agentes de codigo (Claude Code, Codex, Cursor, etc.) trabajando en este repo.
**La fuente canonica y detallada es `CLAUDE.md`** - leela completa antes de tocar codigo. Este archivo es el resumen operativo.

## Que es Plainspoken

Suite de productividad por voz 100% local para Windows: dictado push-to-talk (Ctrl+Alt),
web app en localhost:5000 (reuniones con minutas, inbox, notas, vocabulario) y watcher de
OneDrive/Recordings. Stack: faster-whisper (CUDA), Ollama + Gemma 3 4B, FastAPI, JS vanilla
+ Tailwind CDN (sin React, sin build step), SQLite via SQLAlchemy.

## Entorno

- Usa el interprete Python correcto del proyecto (confirmalo con
  `python -c "import sys; print(sys.executable)"` antes de correr tests).
- La app corre como Tarea Programada de Windows "Plainspoken" (`pythonw.exe run.py --no-overlay`).
  Para desplegar cambios: verificar que no haya grabacion en curso (`GET /api/meetings/recording-status`),
  matar el proceso pythonw de run.py y `schtasks /run /tn Plainspoken`.
- Logs en `logs/flow.log` (rotacion diaria). Todos los print() van ahi.

## Reglas criticas (violarlas rompe produccion)

1. **Bloque DLLs NVIDIA**: `run.py`, `app/dictation.py`, `app/watcher.py` y `app/whisper_service.py`
   registran las DLLs de CUDA al inicio. NO tocar. Todo entry point nuevo que importe
   faster_whisper necesita el mismo bloque antes de cualquier import.
2. **Patch de soundcard**: `mediafoundation.py` de la libreria soundcard esta parcheado
   (`.copy()` en frombuffer, linea ~761). Si se actualiza soundcard via pip hay que re-aplicarlo.
3. **COM por thread en recorder**: `_loopback_capture` hace `CoInitializeEx` propio.
   Sin eso, la segunda reunion de la sesion muere con 0x800401f0.
4. **No quitar los `fill_gap_to_now`** del recorder: mantienen alineado el estereo cuando
   un canal se cae/reconecta y compensan el arranque tardio del canal sistema.
5. **No sobreescribir `app/paste_service.py`**: preserva el clipboard del usuario con
   verificacion de sequence number. El usuario puede estar dictando con cosas
   copiadas pendientes de pegar.
6. **Vocabulario protegido**: la tabla `vocabulary` tiene entradas `protected=True` pre-pobladas.

## Arquitectura del recorder (app/recorder.py)

- Audio a disco cada ~1s en `recordings/inflight/`; crash recovery automatico al arrancar
  (`recover_inflight()` + `_cleanup_stuck_recordings()` en web/api.py).
- Canales independientes con reconexion automatica y relleno de silencio; auto-stop solo si
  todos los canales activos llevan >30s muertos.
- Threads con generation counter (`_still_mine(gen)`); `stop()` devuelve dict y nunca lanza.
- Mix final por chunks de 1 minuto (reuniones de horas no entran en RAM).
- `stop_reason` en Meeting: manual, silence, max_duration, audio_error, crash_recovered, crash.

## Verificacion

- Suite de tests con pytest (`python -m pytest -q`). Ademas: `node --check
  web/static/js/app.js` para el frontend, y pruebas funcionales reales contra
  los endpoints en localhost:5000 para lo que los tests no cubren (audio real).
- Los cambios al recorder se prueban con grabaciones reales cortas (los
  dispositivos de audio funcionan en modo compartido: se puede grabar aunque
  Plainspoken este corriendo).
- Borrar las reuniones de prueba creadas via API al terminar.
