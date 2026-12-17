"""
Transcribe un audio (mp3, wav, m4a, ogg, opus, flac...) usando el stack de
Whisper de Plainspoken. Genera un .txt junto al archivo original.

Hermano de transcribe_video.py, mismo flujo. La diferencia es un chequeo
extra pensado para archivos que vienen de OneDrive/el celular: si el archivo
todavia se esta sincronizando (Files On-Demand reserva el tamano final en
disco antes de que el contenido termine de bajar), transcribirlo de una
mostraria solo la parte ya descargada sin avisar - exactamente lo que le paso
a la reunion de Pablo Morales (Plainspoken la proceso con 9:47 de audio cuando el
archivo real tenia 35:53, y esos ~26 minutos nunca se transcribieron).

Uso:
    python transcribe_audio.py "ruta\al\audio.mp3"
    python transcribe_audio.py "ruta\al\audio.mp3" --timestamps
    python transcribe_audio.py "ruta\al\audio.mp3" --lang en   (auto: --lang auto)
    python transcribe_audio.py "ruta\al\audio.mp3" --no-check-stable
"""

import os
import sys
import time
from pathlib import Path

# CUDA DLL block (requerido antes de importar faster_whisper en Windows)
if sys.platform == "win32":
    _sp_root = Path(sys.executable).parent / "Lib" / "site-packages" / "nvidia"
    if _sp_root.is_dir():
        _dll_dirs = []
        for _sub in _sp_root.iterdir():
            _bin = _sub / "bin"
            if _bin.is_dir():
                os.add_dll_directory(str(_bin))
                _dll_dirs.append(str(_bin))
        if _dll_dirs:
            os.environ["PATH"] = os.pathsep.join(_dll_dirs) + os.pathsep + os.environ.get("PATH", "")

# Asegura que los imports de Plainspoken funcionen desde cualquier CWD
ROOT = Path(__file__).parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
from faster_whisper import WhisperModel

AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".ogg", ".opus", ".flac", ".aac", ".wma"}

# Cuantas veces releer la duracion antes de rendirse y avisar que puede estar
# incompleta. Cada intento espera STABLE_CHECK_INTERVAL segundos.
STABLE_CHECK_ATTEMPTS = 10
STABLE_CHECK_INTERVAL = 3.0


def fmt_time(seconds: float) -> str:
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:05.2f}"


def probe_duration_seconds(path: Path) -> float | None:
    """Lee la duracion del contenedor sin decodificar el audio entero (rapido).
    None si no se pudo leer (archivo corrupto, formato raro, etc)."""
    try:
        import av
        with av.open(str(path)) as container:
            if container.duration is None:
                return None
            return container.duration / 1_000_000  # av.duration esta en microsegundos
    except Exception:
        return None


def wait_for_stable_duration(path: Path) -> float | None:
    """Relee la duracion del archivo un par de veces antes de transcribir.

    OneDrive Files On-Demand reserva el tamano final en disco apenas empieza
    a sincronizar; el contenido real sigue bajando en segundo plano. Un chequeo
    de "tamano de bytes estable" (que es lo que hace app/watcher.py) no detecta
    esto - el tamano ya esta completo desde el arranque. Comparar la DURACION
    leida si atrapa el caso: si sigue creciendo, el archivo no esta listo.

    Devuelve la ultima duracion leida (float) o None si no se pudo determinar.
    Nunca bloquea para siempre: despues de STABLE_CHECK_ATTEMPTS avisa y sigue.
    """
    prev = probe_duration_seconds(path)
    if prev is None:
        print("[Stable-check] No se pudo leer la duracion del archivo (formato raro?), sigo sin verificar.")
        return None

    for attempt in range(1, STABLE_CHECK_ATTEMPTS + 1):
        time.sleep(STABLE_CHECK_INTERVAL)
        cur = probe_duration_seconds(path)
        if cur is not None and abs(cur - prev) < 0.5:
            if attempt > 1:
                print(f"[Stable-check] Duracion estable en {cur:.0f}s tras {attempt} chequeos.")
            return cur
        print(f"[Stable-check] La duracion sigue cambiando ({prev and f'{prev:.0f}s'} -> "
              f"{cur and f'{cur:.0f}s'}) - el archivo probablemente sigue sincronizando. "
              f"Reintento {attempt}/{STABLE_CHECK_ATTEMPTS}...")
        prev = cur

    print("AVISO: la duracion no se estabilizo tras "
          f"{STABLE_CHECK_ATTEMPTS * STABLE_CHECK_INTERVAL:.0f}s de espera. "
          "Sigo igual, pero si esto viene de OneDrive/el celular la transcripcion "
          "puede quedar incompleta (parte del audio todavia no bajo a disco). "
          "Espera a que termine de sincronizar y corre el script de nuevo si el "
          "resultado se ve corto.")
    return prev


def _is_cuda_dll_error(exc: Exception) -> bool:
    """True si la excepcion es por una DLL de NVIDIA faltante (cublas/cudnn),
    no por un problema real de GPU. Pasa cuando el script se corre con un
    interprete de Python que no tiene instalados los paquetes nvidia-*-cu12
    (pip los trae junto con faster-whisper, pero un venv de OTRO proyecto no
    los tiene). ctranslate2.get_supported_compute_types("cuda") no detecta
    esto - solo mira si el driver/GPU existe, no si el interprete actual
    tiene las DLLs instaladas."""
    msg = str(exc).lower()
    return "cublas" in msg or "cudnn" in msg or "is not found or cannot be loaded" in msg


def _find_gpu_python() -> str | None:
    """Busca un interprete de Python en esta maquina que si tenga las DLLs de
    NVIDIA instaladas, para sugerirlo en el mensaje de error. Best-effort:
    None si no encuentra nada (la sugerencia generica alcanza igual)."""
    import glob
    local_appdata = os.environ.get("LOCALAPPDATA", "")
    if not local_appdata:
        return None
    for exe in glob.glob(str(Path(local_appdata) / "Programs" / "Python" / "Python3*" / "python.exe")):
        if (Path(exe).parent / "Lib" / "site-packages" / "nvidia" / "cublas").is_dir():
            return exe
    return None


def transcribe(audio_path: Path, with_timestamps: bool, language: str = None, output_path: Path = None) -> str:
    model_size = config.get("whisper_model")
    if language is None:
        language = config.get("language")
    elif language == "auto":
        language = None

    # Detectar GPU
    try:
        import ctranslate2
        cuda_types = ctranslate2.get_supported_compute_types("cuda")
        device = "cuda" if cuda_types else "cpu"
    except Exception:
        device = "cpu"

    compute = "float16" if device == "cuda" else "int8"

    # Un solo reintento: si CUDA existe segun ctranslate2 pero cargar/usar el
    # modelo falla por una DLL de NVIDIA faltante (interprete equivocado, ver
    # _is_cuda_dll_error), cae a CPU en vez de crashear. Mas lento, pero
    # termina el trabajo en la primera corrida en vez de que el usuario tenga
    # que reintentar a mano con otro python.
    already_fell_back = False
    while True:
        print(f"[Whisper] Modelo={model_size}  Dispositivo={device}  Compute={compute}")
        try:
            model = WhisperModel(model_size, device=device, compute_type=compute)

            print(f"[Whisper] Transcribiendo: {audio_path.name}")
            t0 = time.time()

            segments, info = model.transcribe(
                str(audio_path),
                language=language,
                beam_size=5,
                vad_filter=True,
                vad_parameters=dict(min_silence_duration_ms=500),
            )

            # Escritura incremental: si el proceso muere a mitad, lo transcrito
            # ya esta en disco. write("w") trunca: si esto es un reintento tras
            # la caida de CUDA, no queda basura del intento anterior.
            lines = []
            out_f = open(output_path, "w", encoding="utf-8") if output_path else None
            try:
                for seg in segments:
                    text = seg.text.strip()
                    if not text:
                        continue
                    if with_timestamps:
                        line = f"[{fmt_time(seg.start)} --> {fmt_time(seg.end)}]  {text}"
                    else:
                        line = text
                    lines.append(line)
                    if out_f:
                        out_f.write(line + "\n")
                        out_f.flush()
            finally:
                if out_f:
                    out_f.close()

            elapsed = time.time() - t0
            print(f"[Whisper] Listo: {info.duration:.0f}s de audio transcrito en {elapsed:.0f}s")

            return "\n".join(lines) if with_timestamps else " ".join(lines)

        except Exception as e:
            if device == "cuda" and not already_fell_back and _is_cuda_dll_error(e):
                already_fell_back = True
                print(f"[Whisper] GPU no disponible en este interprete de Python: {e}")
                gpu_python = _find_gpu_python()
                if gpu_python:
                    print(f"[Whisper] Encontre un interprete con soporte CUDA: {gpu_python}")
                    print(f'[Whisper] Para usar GPU (mucho mas rapido), corre: "{gpu_python}" '
                          f'"{Path(__file__).resolve()}" "{audio_path}"')
                else:
                    print("[Whisper] Esto pasa cuando 'python' resuelve al venv de otro proyecto "
                          "que no tiene faster-whisper con soporte CUDA instalado. Segui igual con "
                          "el interprete que uso Plainspoken para instalarse.")
                print("[Whisper] Sigo esta corrida en CPU (mas lento, pero no se cae)...")
                device, compute = "cpu", "int8"
                continue
            raise


def main():
    args = sys.argv[1:]
    if not args:
        print("Uso: python transcribe_audio.py \"ruta\\al\\audio.mp3\" [--timestamps] [--lang xx] [--no-check-stable]")
        sys.exit(1)

    audio_path = Path(args[0])
    with_timestamps = "--timestamps" in args
    skip_stable_check = "--no-check-stable" in args

    language = None
    if "--lang" in args:
        idx = args.index("--lang")
        if idx + 1 >= len(args):
            print("Error: --lang requiere un valor (ej: --lang en, --lang auto)")
            sys.exit(1)
        language = args[idx + 1]

    if not audio_path.exists():
        print(f"Error: no se encuentra el archivo: {audio_path}")
        sys.exit(1)

    if audio_path.suffix.lower() not in AUDIO_EXTENSIONS:
        print(f"[Aviso] Extension '{audio_path.suffix}' no es un audio tipico ({', '.join(sorted(AUDIO_EXTENSIONS))}). "
              "Sigo igual, faster-whisper decodifica casi cualquier formato.")

    if not skip_stable_check:
        wait_for_stable_duration(audio_path)

    output_path = audio_path.with_suffix(".txt")
    if output_path.exists():
        output_path = audio_path.with_name(audio_path.stem + "_transcripcion.txt")

    print(f"Output: {output_path}")
    transcript = transcribe(audio_path, with_timestamps, language, output_path)

    print(f"\nGuardado en: {output_path}")
    print(f"Palabras aprox: {len(transcript.split())}")
    sys.stdout.flush()
    # Salida dura: evita crashes en el teardown nativo de CUDA/ctranslate2
    os._exit(0)


if __name__ == "__main__":
    main()
