# Plainspoken

**Open-source dictation and meeting notes for Windows, macOS and Linux.** On Windows, hold `Ctrl+Alt`, speak and release to paste text into the active app. Follow a meeting transcript as you take notes, or [turn an interview into a process map](INTERVIEWS.md). Built for Spanish and English.

[Interactive examples](https://franciscoabad-founder.github.io/plainspoken/?lang=en) · [Install](#quickstart) · [Leer en español](README.es.md) · [MIT](LICENSE)

[![Example of spoken words turned into a chat message](site/preview.png)](https://franciscoabad-founder.github.io/plainspoken/?lang=en)

## Quickstart

[Windows 10 / 11 · x64](https://github.com/franciscoabad-founder/plainspoken/releases/download/desktop-0.1.0/plainspoken.zip) · [macOS 15+ · Intel](https://github.com/franciscoabad-founder/plainspoken/releases/download/desktop-0.1.0/Plainspoken-macOS-x86_64.tar.gz) · [Linux x86_64 · Ubuntu](https://github.com/franciscoabad-founder/plainspoken/releases/download/desktop-0.1.0/Plainspoken-Linux-x86_64.tar.gz)

**Windows** · Extract the ZIP and open **Install Plainspoken.cmd**. Click **Dictar**, allow microphone access, speak and click **Terminar**. Use Ctrl + Alt in other apps.

**macOS and Linux** · [Preview packages, permissions and limitations](DESKTOP.md).

### Alternative Windows installation

Windows 10 or 11 (x64) and a microphone. No admin rights, no Python needed.

From the extracted folder, run

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

The [installer](install.ps1) manages Python 3.12, adds a Start menu shortcut and starts Plainspoken with Windows. To update, finish any recording, quit from the tray and rerun the command. Settings and history stay in `%LOCALAPPDATA%\Plainspoken`. For options such as `-NoAutostart` or `-WithLocalWhisper`, download the script and run it with the desired switches.

1. Open **Ajustes** (Settings). The interface is primarily Spanish. Check the microphone and change the language from `es` to `en` for English. Allow about 150 MB for the first local Whisper download.
2. In Notepad, hold `Ctrl+Alt`, speak and release. A CPU can be slower than a supported NVIDIA GPU.
3. For local cleanup, summaries and interviews, install Ollama separately and run `ollama pull gemma3:4b`. Cloud providers are optional and may charge for usage.

Before uninstalling, quit the app and back up your data. **If you installed an earlier version, update first. Older uninstallers can delete interview files in `data/interviews`.**

Uninstall: `powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Plainspoken\uninstall.ps1"` (keeps your data; add `-Purge` to delete it too).

From source (developers): `git clone`, then `pip install -r requirements.txt` and `python run.py` with Python 3.12.

## Configuration and optional dependencies

Edit `settings.json` with the app closed. For a source install only, copy `settings.example.json` first if the file is missing.

- `elevenlabs_api_key` (default `""`): enables realtime dictation when `dictation_stt_provider` is `"elevenlabs_realtime"`. Empty key = realtime is skipped silently.
- `groq_api_key` (default `""`): cloud Whisper and cleanup through Groq (set `stt_provider` / `llm_provider` to `"groq"`).
- `dictation_stt_provider` (default `"default"`): with no ElevenLabs key it always falls back to Groq (if configured) and then to the local model.

Optional packages. Plainspoken starts without any of them; the feature that needs one turns itself off:

| Package | Used for | If missing |
|---|---|---|
| `websockets` | ElevenLabs realtime dictation | Dictation uses Groq or local Whisper |
| `livekit` | Echo cancellation in meetings | Simpler echo gate is used |
| `sherpa-onnx` / `onnxruntime` | Speaker diarization in meetings | Everyone on the system channel is one speaker |
| `rapidfuzz` | Fuzzy match when merging meeting channels | Slower difflib fallback |

## Features

- **Dictation anywhere.** Hold `Ctrl+Alt` in any app. `Ctrl+Alt+Space` for hands-free. Text is pasted into the active window and your clipboard is restored.
- **Private mode.** `Ctrl+Alt+P` runs that dictation on the local model only. Nothing goes to the cloud.
- **Meetings.** Records mic and system audio, shows a live transcript in a notes window, and writes a summary based on the notes you typed. Echo cancellation keeps the other side's voice out of your mic channel when you use laptop speakers.
- **Inbox.** Every dictation is saved locally. Search, copy, edit.
- **Vocabulary.** Add names and jargon. Fix a word in the inbox and it learns the correction.
- **Phone recordings.** Drop audio files in a watched folder and they get transcribed and summarized.
- **Stays working.** A watchdog brings the hotkey back when Windows silently drops it after sleep.

## Privacy

- There is no Plainspoken server, account or telemetry.
- In cloud mode your audio goes to the provider you picked, under your key and their terms.
- Private mode is local only.
- History lives in a SQLite file on your disk.

- Cloud cleanup or summaries can send text even when transcription is local. Keep both providers local and sync disabled for offline use.
- [Interview notes and process maps](INTERVIEWS.md) live in `data/interviews`.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Include your Windows version, the failed step and a redacted error message. Keep API keys, recordings and private transcripts out of issues.
