<!-- MARCADOR: la URL del repo https://github.com/franciscoabad-founder/plainspoken no es definitiva. -->
# Plainspoken

**Habla como hablas de verdad.** Dictado con tecla y notas de reunión para Windows, open source. Texto listo en menos de un segundo, centavos por hora con tu propia clave o todo local, y buen manejo del español y el inglés.

<!-- TODO: reemplazar por el GIF demo de 20 s (frase mezclada, cronómetro en pantalla). -->
![Demo: espacio reservado para un GIF de 20 segundos de un dictado en español e inglés](docs/demo-placeholder.gif)

<!-- TODO: badges reales cuando el repo sea público -->
![licencia](https://img.shields.io/badge/license-MIT-blue) ![plataforma](https://img.shields.io/badge/platform-Windows-0078D6) ![versión](https://img.shields.io/badge/release-TODO-lightgrey)

[Read in English](README.md)

## Por qué

Trabajo en español lleno de palabras en inglés: standup, pull request, deploy, nombres de herramientas. Quería dictado y notas de reunión en una sola app gratis que respete los dos idiomas, sin suscripción de $12 a $15 al mes ni cuenta. Como referencia, la propia documentación de Wispr Flow dice que detecta [un idioma por dictado](https://docs.wisprflow.ai/articles/3191899797-use-flow-with-multiple-languages).

Plainspoken manda tu audio a ElevenLabs Scribe en tiempo real mientras hablas. En nuestra prueba con 10 frases de dictado que mezclan español e inglés, Plainspoken (con ElevenLabs Scribe) dejó cada palabra en su idioma original, sin traducir nada. Una limpieza corrige puntuación y muletillas, con la instrucción de no traducir.

Es un proyecto personal que uso todos los días, abierto para quien lo quiera. No es una empresa ni tiene garantía de servicio.

## Instalación rápida

Windows 10 u 11 y un micrófono. Sin permisos de administrador y sin instalar Python antes.

Abre PowerShell (menú Inicio, escribe "PowerShell") y pega:

```powershell
irm https://raw.githubusercontent.com/franciscoabad-founder/plainspoken/main/install.ps1 | iex
```

Instala todo en `%LOCALAPPDATA%\Plainspoken` (su propio Python con [uv](https://docs.astral.sh/uv/), paquetes de PyPI), crea un acceso en el menú Inicio, hace que Plainspoken arranque con Windows y lo abre. Tarda de 1 a 3 minutos. Para actualizar, vuelve a pegar la misma línea; tus ajustes e historial se conservan.

Opciones (baja `install.ps1` de la última versión publicada y corre `powershell -ExecutionPolicy Bypass -File install.ps1 <opciones>`): `-WithLocalWhisper` agrega las librerías de GPU NVIDIA para transcribir rápido en local, `-NoAutostart` no lo arranca con Windows, `-InstallDir <ruta>` lo instala en otra carpeta.

Después abre `http://localhost:5000` (o la ventana de Plainspoken), entra a Ajustes y pega una clave de API de ElevenLabs o Groq. ¿Sin clave? El dictado usa el modelo Whisper local (baja ~1,5 GB la primera vez; una GPU NVIDIA ayuda mucho).

Después mantén `Ctrl+Alt`, habla y suelta.

Desinstalar: `powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Plainspoken\uninstall.ps1"` (conserva tus datos; agrega `-Purge` para borrarlos también).

Desde el código (desarrolladores): `git clone`, luego `pip install -r requirements.txt` y `python run.py` con Python 3.12.

## Configuración y dependencias opcionales

Copia `settings.example.json` a `settings.json` (está en .gitignore). Claves:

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

## Qué tan rápido

Medido en dictados reales con ElevenLabs Scribe en tiempo real:

| Paso | Tiempo después de soltar la tecla |
|---|---|
| Transcripción lista | 0,2 a 0,7 s |
| Limpieza (LLM en Groq) y pegado | unos 0,4 a 0,9 s más |
| **Texto en tu app** | **normalmente alrededor de un segundo** |

El audio viaja mientras todavía hablas, así que al soltar queda poco por hacer. Si ElevenLabs no devuelve texto, Plainspoken pasa a Groq Whisper y luego al modelo local.

## Proveedores y costos

Plainspoken es gratis. Al proveedor de voz le pagas tú directamente, a sus precios publicados (revisados el 16-dic-2026):

| Motor | Precio por hora de audio | 8 h/mes (~20 min/día) | Español + inglés | El audio sale de tu PC |
|---|---|---|---|---|
| ElevenLabs Scribe en tiempo real | ~$0,22 | ~$1,76 | Dejó cada palabra en su idioma en nuestra prueba de 10 frases | Sí, a ElevenLabs |
| Groq Whisper | ~$0,04 | ~$0,32 | Respetó los dos idiomas en nuestra prueba con idioma sin fijar o en español; fijarlo en inglés traduce | Sí, a Groq |
| faster-whisper local | $0 | $0 | Respetó los dos idiomas en nuestra prueba con idioma sin fijar o en español | No |

La limpieza en Groq suma unos centavos al mes. Como referencia, las suscripciones de dictado cuestan entre $12 y $15 al mes.

## Funciones

- **Dictado en cualquier app.** Mantén `Ctrl+Alt`. `Ctrl+Alt+Espacio` para manos libres. El texto se pega en la ventana activa y tu portapapeles vuelve a como estaba.
- **Modo privado.** `Ctrl+Alt+P` hace ese dictado solo con el modelo local. Nada va a la nube.
- **Reuniones.** Graba micrófono y audio del sistema, muestra la transcripción en vivo en una ventana de notas y arma un resumen a partir de lo que escribiste. La cancelación de eco evita que la voz del otro se cuele en tu canal con los parlantes de la laptop.
- **Bandeja.** Cada dictado se guarda en tu equipo. Buscar, copiar, editar.
- **Vocabulario.** Agrega nombres y jerga. Corrige una palabra en la bandeja y aprende.
- **Grabaciones del celular.** Deja audios en una carpeta vigilada y se transcriben y resumen solos.
- **No se cae.** Un vigilante revive el atajo de teclado cuando Windows lo suelta después de suspender.

## Privacidad

- No hay servidor de Plainspoken, ni cuenta, ni telemetría.
- En modo nube tu audio va al proveedor que elegiste, con tu clave y bajo sus condiciones.
- El modo privado es solo local.
- El historial vive en un archivo SQLite en tu disco.

## Comparación

Solo datos verificados. "—" significa que no lo sabemos, no que falte.

| | Plainspoken | Wispr Flow | Superwhisper | Handy | Granola |
|---|---|---|---|---|---|
| Open source | MIT | No | No | MIT | No |
| Plataformas | Solo Windows | Mac, Win, iOS, Android | Mac, Win, iOS | Win, Mac, Linux | Mac, Win, iOS |
| Precio | Gratis + tu API | $15/mes, $12 anual | $8,49/mes (fuente externa) | Gratis | Plan gratis; Business $14/usuario/mes |
| Español + inglés en una frase | Dejó cada palabra en su idioma en nuestra prueba de 10 frases | Un idioma por dictado (su documentación) | — | — | — |
| Tu propia clave | Sí | — | — | Funciona sin internet | — |
| Modo 100% local | Sí (modo privado) | — | — | Sí | — |
| Notas de reunión | Sí | — | — | No | Sí |

Fuentes: [idiomas en Wispr Flow](https://docs.wisprflow.ai/articles/3191899797-use-flow-with-multiple-languages), [precios de Wispr Flow](https://wisprflow.ai/pricing), [precios de Superwhisper (fuente externa)](https://www.getvoibe.com/resources/superwhisper-pricing/), [Handy](https://github.com/cjpais/Handy), [precios de Granola](https://www.granola.ai/blog/granola-pricing-teams-per-user-enterprise). ¿Ves un error? Abre un issue.

## Hoja de ruta

- [ ] Instalador de un clic (TODO antes del lanzamiento)
- [ ] Pantalla de primer arranque para las claves
- [ ] Prueba con 30 a 50 dictados reales mezclados, de varias personas, publicada con el audio
- [ ] Plainspoken Cloud, solo si hay gente dispuesta a pagarlo (ver la lista de espera en el sitio)

No está previsto: Mac ni Linux. El atajo, el overlay y la captura de audio usan APIs de Windows. En Mac o Linux, prueba Handy.

## Contribuir

Issues y PRs bienvenidos, ver [CONTRIBUTING.md](CONTRIBUTING.md). Hay un solo mantenedor, así que no hay tiempo de respuesta prometido. Lo que más ayuda en un reporte: versión de Windows, modelo de micrófono y el log de `logs/`.

## Licencia

MIT, ver [LICENSE](LICENSE). Si te ahorra una suscripción, puedes [apoyar el proyecto](https://github.com/sponsors/franciscoabad-founder) <!-- TODO: confirmar URL de Sponsors -->.
