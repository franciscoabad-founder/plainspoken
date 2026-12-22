# Plainspoken

**Dictado y notas de reunión para Windows, macOS y Linux, gratis y de código abierto.** En Windows, mantén `Ctrl+Alt`, habla y suelta para pegar el texto en la aplicación activa. Sigue la transcripción de una reunión mientras tomas notas o [convierte una entrevista en un mapa de procesos](INTERVIEWS.md). Pensado para español e inglés.

[Ejemplos interactivos](https://franciscoabad-founder.github.io/plainspoken/?lang=es) · [Instalar](#instalación-rápida) · [Read in English](README.md) · [MIT](LICENSE)

[![Ejemplo de dictado convertido en mensaje](site/preview.png)](https://franciscoabad-founder.github.io/plainspoken/?lang=es)

## Instalación rápida

[Windows 10 / 11 · x64](https://github.com/franciscoabad-founder/plainspoken/releases/download/desktop-0.1.0/plainspoken.zip) · [macOS 15+ · Intel](https://github.com/franciscoabad-founder/plainspoken/releases/download/desktop-0.1.0/Plainspoken-macOS-x86_64.tar.gz) · [Linux x86_64 · Ubuntu](https://github.com/franciscoabad-founder/plainspoken/releases/download/desktop-0.1.0/Plainspoken-Linux-x86_64.tar.gz)

**Windows** · Extrae el ZIP y abre **Install Plainspoken.cmd**. Cuando veas la pantalla de prueba, pulsa **Dictar**, permite el micrófono, habla y pulsa **Terminar**. Para otras aplicaciones usa Ctrl + Alt.

**macOS y Linux** · [Paquetes de prueba, permisos y limitaciones](DESKTOP.md).

### Instalación alternativa para Windows

Windows 10 u 11 (x64) y un micrófono. Sin permisos de administrador y sin instalar Python antes.

En la carpeta extraída ejecuta

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

El [instalador](install.ps1) configura Python 3.12, crea un acceso en Inicio y hace que Plainspoken arranque con Windows. Para actualizar, termina la grabación, sal desde la bandeja del sistema y vuelve a ejecutar el comando. Los ajustes y el historial se conservan en `%LOCALAPPDATA%\Plainspoken`. Para usar opciones como `-NoAutostart` o `-WithLocalWhisper`, descarga el script y ejecútalo con las opciones que quieras.

1. En **Ajustes**, revisa el micrófono y el idioma. El valor inicial es `es`. La primera descarga del modelo local de Whisper ocupa unos 150 MB.
2. En el Bloc de notas, mantén `Ctrl+Alt`, habla y suelta. En CPU puede tardar más que con una GPU NVIDIA compatible.
3. Para limpiar texto, generar minutas y hacer entrevistas en local, instala Ollama por separado y ejecuta `ollama pull gemma3:4b`. Los proveedores en la nube son opcionales y pueden cobrar por uso.

Antes de desinstalar, cierra la app y respalda tus datos. **Si ya tenías instalada una versión anterior, actualiza primero. Los desinstaladores antiguos pueden borrar las entrevistas en `data/interviews`.**

Desinstalar: `powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Plainspoken\uninstall.ps1"` (conserva tus datos; agrega `-Purge` para borrarlos también).

Desde el código (desarrolladores): `git clone`, luego `pip install -r requirements.txt` y `python run.py` con Python 3.12.

## Configuración y dependencias opcionales

Edita `settings.json` con la app cerrada. Si instalaste desde el código y falta ese archivo, copia primero `settings.example.json`.

- `elevenlabs_api_key` (por defecto `""`): activa el dictado en tiempo real si `dictation_stt_provider` es `"elevenlabs_realtime"`. Sin clave, se salta sin error.
- `groq_api_key` (por defecto `""`): Whisper en la nube y limpieza con Groq (pon `stt_provider` / `llm_provider` en `"groq"`).
- `dictation_stt_provider` (por defecto `"default"`): sin clave de ElevenLabs siempre cae a Groq (si está configurado) y luego al modelo local.

Paquetes opcionales. Plainspoken arranca sin ninguno; la función que lo necesita se apaga sola:

| Paquete | Para qué | Si falta |
|---|---|---|
| `websockets` | Dictado en tiempo real con ElevenLabs | Usa Groq o Whisper local |
| `livekit` | Cancelación de eco en reuniones | Usa una compuerta de eco más simple |
| `sherpa-onnx` / `onnxruntime` | Separar hablantes en reuniones | Todo el canal del sistema es un solo hablante |
| `rapidfuzz` | Comparación aproximada al unir canales | Usa difflib, más lento |

## Funciones

- **Dictado en cualquier app.** Mantén `Ctrl+Alt`. `Ctrl+Alt+Espacio` para manos libres. El texto se pega en la ventana activa y tu portapapeles vuelve a como estaba.
- **Modo privado.** `Ctrl+Alt+P` hace ese dictado solo con el modelo local. Nada va a la nube.
- **Reuniones.** Graba micrófono y audio del sistema, muestra la transcripción en vivo en una ventana de notas y arma un resumen a partir de lo que escribiste. La cancelación de eco evita que la voz del otro se cuele en tu canal con los parlantes de la laptop.
- **Bandeja.** Cada dictado se guarda en tu equipo. Buscar, copiar, editar.
- **Vocabulario.** Agrega nombres y jerga. Corrige una palabra en la bandeja y aprende.
- **Grabaciones del celular.** Deja audios en una carpeta vigilada y se transcriben y resumen solos.
- **Recuperación del atajo.** Un vigilante revive el atajo de teclado cuando Windows lo suelta después de suspender.

## Privacidad

- No hay servidor de Plainspoken, ni cuenta, ni telemetría.
- En modo nube tu audio va al proveedor que elegiste, con tu clave y bajo sus condiciones.
- El modo privado es solo local.
- El historial vive en un archivo SQLite en tu disco.

- La limpieza de texto o las minutas en la nube pueden enviar texto aunque transcribas en local. Para trabajar sin conexión usa ambos proveedores locales y desactiva la sincronización.
- Las [entrevistas y los mapas de procesos](INTERVIEWS.md) se guardan en `data/interviews`.

## Contribuir

Consulta [CONTRIBUTING.md](CONTRIBUTING.md). Incluye la versión de Windows, el paso que falló y el mensaje de error sin datos personales. Evita publicar claves, grabaciones o transcripciones privadas.
