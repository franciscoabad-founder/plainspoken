# Plainspoken desktop preview

These packages run locally. No API key is needed for dictation. The first local dictation downloads the multilingual Whisper base model (about 150 MB). The interface is mainly Spanish. Select English or Español on the microphone screen.

## Windows 10 / 11 x64

Extract the ZIP, open **Install Plainspoken.cmd** and wait for the app to open. The installer manages Python 3.12 for your user and adds a Start menu shortcut. It also starts the app at login. To opt out, run the installer with `-NoAutostart`. Quit from the tray before updating or uninstalling.

## macOS 15+ on Apple Silicon or Intel

Choose arm64 for Apple Silicon or x86_64 for Intel. Extract the archive to a writable folder. Open **Plainspoken.command**. This is an unsigned preview. If macOS blocks it, do not disable system protections. Keep the terminal open. The interface opens in your default browser. Allow microphone access when you press **Dictar**. The optional global shortcut also needs microphone, Accessibility and Input Monitoring permissions for the launching app. Use Control + Option, not Command.

## Linux x86-64

Extract the archive and run `./Plainspoken.command` from the extracted folder. Keep the terminal open. Under Wayland use **Dictar** and **Copiar texto**. On X11, native Ctrl + Alt dictation and microphone recording also require PortAudio and a working desktop audio input. On Ubuntu the runtime package is `libportaudio2`.

## First use

1. Open [the microphone screen](http://localhost:5000/start) if the window doesn't open automatically. Only run one copy at a time. If port 5000 is busy, set another free port in settings.json and use that port in the URL.
2. Press **Dictar**, allow microphone access, speak, then press **Terminar**. Each recording is limited to 60 seconds. The browser sends audio to the local app. This test does not save a copy to your inbox. Review names and numbers, then copy your text before leaving.
3. When the shortcut is ready, hold it in a text editor and release to insert text. Regular shortcut dictations are stored in the local inbox. With restricted desktop permissions, use the microphone screen instead.
4. Open **Abrir la aplicación** for your inbox, notes, vocabulary and interviews. Local summaries require a separate Ollama installation with `ollama pull gemma3:4b`. Cloud providers are optional.

On macOS and Linux the UI runs in your browser. Tray, overlay, startup shortcuts and system audio capture are Windows features. Meeting capture on portable builds requires a working native microphone. Finish any recording and press Ctrl+C in the terminal to quit. Preserve the extracted folder. It holds settings.json, db, recordings and data/interviews. Back it up before replacing the package.

## Build and test

The desktop workflow runs the Windows installer with developer tools removed from PATH and managed Python required. It builds platform-specific archives on macOS and Ubuntu, extracts them at a new path and checks the resolved interpreter, web app, inbox, file transcription and local PCM endpoint. The test fixture is a synthetic English sentence rendered using Windows speech synthesis. Physical microphones, desktop permission prompts and global keyboard events need separate hardware checks.
