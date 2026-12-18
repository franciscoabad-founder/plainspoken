# Plainspoken

**Open-source voice memory for Windows.** Plainspoken turns what you say into text you keep: push-to-talk dictation that pastes into any app, live meeting transcription with notes and minutes, AI interviews that turn a conversation about your work into notes and process maps, and a vocabulary that learns your words. Notes can flow into your own knowledge base through a webhook you control. Spanish and English come first. Bring your own API keys or run fully local.

<!-- TODO: replace with the 20 s demo GIF (mixed sentence, stopwatch on screen). -->
![Demo: placeholder for a 20 second GIF of a mixed Spanish/English dictation](docs/demo-placeholder.gif)

<!-- TODO: real badges once the repo is public -->
![license](https://img.shields.io/badge/license-MIT-blue) ![platform](https://img.shields.io/badge/platform-Windows-0078D6) ![release](https://img.shields.io/badge/release-TODO-lightgrey)

[Leer en español](README.es.md)

## Why

I work in Spanish full of English words: standup, pull request, deploy, the names of tools. I wanted dictation and meeting notes in one free app that respects both languages, without a $12-15/month subscription or an account. For reference, Wispr Flow's own docs say it detects [one language per dictation](https://docs.wisprflow.ai/articles/3191899797-use-flow-with-multiple-languages).

Plainspoken streams your audio to ElevenLabs Scribe realtime while you talk. In our test with 10 dictation sentences mixing Spanish and English, Plainspoken (with ElevenLabs Scribe) left every word in its original language and translated nothing. A cleanup step fixes punctuation and filler words and is told not to translate.

It's a personal project I use every day, released for anyone who wants it. Not a company, no SLA.

## AI interviews

Answer an AI interviewer about your own work, by typing or dictating, and get notes for your personal knowledge base plus a map of each process you describe (who does what, decisions, waits, approvals, rework), saved on your PC as Markdown, JSON and Mermaid. Mark any answer sensitive and it never reaches the model. Details: [INTERVIEWS.md](INTERVIEWS.md).

## Quickstart

Windows 10 or 11 and a microphone. No admin rights, no Python needed.

Open PowerShell (Start menu, type "PowerShell") and paste:

```powershell
irm https://raw.githubusercontent.com/franciscoabad-founder/plainspoken/main/install.ps1 | iex
```

It installs everything into `%LOCALAPPDATA%\Plainspoken` (its own Python via [uv](https://docs.astral.sh/uv/), packages from PyPI), adds a Start Menu shortcut, starts Plainspoken with Windows and opens it. Takes 1 to 3 minutes. Run the same line again to update; your settings and history are kept.

Options (download `install.ps1` from the latest release and run `powershell -ExecutionPolicy Bypass -File install.ps1 <options>`): `-WithLocalWhisper` adds NVIDIA GPU libraries for fast local transcription, `-NoAutostart` skips starting with Windows, `-InstallDir <path>` installs elsewhere.

Then open `http://localhost:5000` (or the Plainspoken window), go to Settings and paste an ElevenLabs or Groq API key. No key? Dictation uses the local Whisper model (downloads ~1.5 GB the first time; an NVIDIA GPU helps a lot).

Then hold `Ctrl+Alt`, speak, release.

Uninstall: `powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Plainspoken\uninstall.ps1"` (keeps your data; add `-Purge` to delete it too).

From source (developers): `git clone`, then `pip install -r requirements.txt` and `python run.py` with Python 3.12.

## Configuration and optional dependencies

Copy `settings.example.json` to `settings.json` (it is gitignored). Keys you can set:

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

## How fast

Measured on real dictations with ElevenLabs Scribe realtime:

| Step | Time after you release the key |
|---|---|
| Transcript ready | 0.2 to 0.7 s |
| Cleanup (Groq LLM) and paste | about 0.4 to 0.9 s more |
| **Text in your app** | **usually under a second or so** |

Audio is streamed while you're still talking, so there's little left to do when you let go. If ElevenLabs returns nothing, Plainspoken falls back to Groq Whisper, then to the local model.

## Providers and costs

Plainspoken is free. You pay the speech provider directly, at their published rates (checked 16 Dec 2026):

| Engine | Price per audio hour | 8 h/month (~20 min/day) | Mixed ES/EN | Audio leaves your PC |
|---|---|---|---|---|
| ElevenLabs Scribe realtime | ~$0.22 | ~$1.76 | Kept every word in its language in our 10-sentence test | Yes, to ElevenLabs |
| Groq Whisper | ~$0.04 | ~$0.32 | Kept both languages in our test with language unset or Spanish; forcing English translates | Yes, to Groq |
| Local faster-whisper | $0 | $0 | Kept both languages in our test with language unset or Spanish | No |

A cleanup pass on Groq adds a few cents a month. For comparison, dictation subscriptions in this space cost $12 to $15 a month.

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

## How it compares

Only facts we could verify. "—" means unknown, not missing.

| | Plainspoken | Wispr Flow | Superwhisper | Handy | Granola |
|---|---|---|---|---|---|
| Open source | MIT | No | No | MIT | No |
| Platforms | Windows only | Mac, Win, iOS, Android | Mac, Win, iOS | Win, Mac, Linux | Mac, Win, iOS |
| Price | Free + your API | $15/mo, $12 yearly | $8.49/mo (third-party source) | Free | Free tier; Business $14/user/mo |
| ES + EN in one sentence | Kept every word in its language in our 10-sentence test | One language per dictation (their docs) | — | — | — |
| Bring your own key | Yes | — | — | Runs offline | — |
| Fully local mode | Yes (private mode) | — | — | Yes | — |
| Meeting notes | Yes | — | — | No | Yes |

Sources: [Wispr Flow languages](https://docs.wisprflow.ai/articles/3191899797-use-flow-with-multiple-languages), [Wispr Flow pricing](https://wisprflow.ai/pricing), [Superwhisper pricing (third-party)](https://www.getvoibe.com/resources/superwhisper-pricing/), [Handy](https://github.com/cjpais/Handy), [Granola pricing](https://www.granola.ai/blog/granola-pricing-teams-per-user-enterprise). Found an error? Open an issue.

## Roadmap

- [ ] One-click installer (TODO before launch)
- [ ] First-run setup screen for API keys
- [ ] Mixed-language test with 30 to 50 real dictations from several speakers, published with the audio
- [ ] Plainspoken Cloud, only if people actually want to pay for it (see the waitlist on the site)

Not planned: Mac or Linux. The hotkey, overlay and audio capture are Windows APIs. On Mac or Linux, try Handy.

## Contributing

Issues and PRs welcome, see [CONTRIBUTING.md](CONTRIBUTING.md). Solo maintainer, so no promised response time. Bug reports with your Windows version, mic model and the log from `logs/` help most.

## License

MIT, see [LICENSE](LICENSE). If it saves you a subscription, you can [sponsor the project](https://github.com/sponsors/franciscoabad-founder) <!-- TODO: confirm Sponsors URL -->.
