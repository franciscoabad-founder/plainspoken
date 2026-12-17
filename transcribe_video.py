"""
Transcribe un video MP4 (u otro formato) usando el stack de Whisper de Plainspoken.
Genera un .txt junto al archivo original.

Uso:
    python transcribe_video.py "ruta\al\video.mp4"
    python transcribe_video.py "ruta\al\video.mp4" --timestamps
    python transcribe_video.py "ruta\al\video.mp4" --lang en   (auto: --lang auto)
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


def fmt_time(seconds: float) -> str:
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:05.2f}"


def transcribe(video_path: Path, with_timestamps: bool, language: str = None, output_path: Path = None) -> str:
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
    print(f"[Whisper] Modelo={model_size}  Dispositivo={device}  Compute={compute}")

    model = WhisperModel(model_size, device=device, compute_type=compute)

    print(f"[Whisper] Transcribiendo: {video_path.name}")
    t0 = time.time()

    segments, info = model.transcribe(
        str(video_path),
        language=language,
        beam_size=5,
        vad_filter=True,
        vad_parameters=dict(min_silence_duration_ms=500),
    )

    # Escritura incremental: si el proceso muere a mitad, lo transcrito ya esta en disco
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


def main():
    args = sys.argv[1:]
    if not args:
        print("Uso: python transcribe_video.py \"ruta\\al\\video.mp4\" [--timestamps]")
        sys.exit(1)

    video_path = Path(args[0])
    with_timestamps = "--timestamps" in args

    language = None
    if "--lang" in args:
        idx = args.index("--lang")
        if idx + 1 >= len(args):
            print("Error: --lang requiere un valor (ej: --lang en, --lang auto)")
            sys.exit(1)
        language = args[idx + 1]

    if not video_path.exists():
        print(f"Error: no se encuentra el archivo: {video_path}")
        sys.exit(1)

    output_path = video_path.with_suffix(".txt")
    if output_path.exists():
        output_path = video_path.with_name(video_path.stem + "_transcripcion.txt")

    print(f"Output: {output_path}")
    transcript = transcribe(video_path, with_timestamps, language, output_path)

    print(f"\nGuardado en: {output_path}")
    print(f"Palabras aprox: {len(transcript.split())}")
    sys.stdout.flush()
    # Salida dura: evita crashes en el teardown nativo de CUDA/ctranslate2
    os._exit(0)


if __name__ == "__main__":
    main()
