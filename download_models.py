"""
Baja los modelos ONNX de diarizacion (separar voces del otro lado de una
reunion) a models/diarization/. Correr una vez:

    python download_models.py

Fuente: releases oficiales de k2-fsa/sherpa-onnx en GitHub.
- pyannote segmentation 3.0 (MIT)            ~7 MB
- CAM++ VoxCeleb (3D-Speaker, Apache 2.0)    ~30 MB
Sin estos archivos Plainspoken funciona igual, solo que no separa voces.
"""

import tarfile
import urllib.parse
from pathlib import Path

import httpx

BASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
DEST = Path(__file__).resolve().parent / "models" / "diarization"
FILES = {
    "speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2": None,
    "speaker-recongition-models/3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx":
        "campplus_en_voxceleb.onnx",
}


def main():
    DEST.mkdir(parents=True, exist_ok=True)
    with httpx.Client(follow_redirects=True, timeout=300) as c:
        for rel, name in FILES.items():
            url = BASE + rel
            fname = name or Path(urllib.parse.urlparse(url).path).name
            out = DEST / fname
            if name and out.exists():
                print(f"ya esta: {out}")
                continue
            if not name and (DEST / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx").exists():
                print("ya esta: segmentacion pyannote")
                continue
            print(f"bajando {url}")
            r = c.get(url)
            r.raise_for_status()
            out.write_bytes(r.content)
            if fname.endswith(".tar.bz2"):
                with tarfile.open(out, "r:bz2") as tf:
                    tf.extractall(DEST, filter="data")
                out.unlink()
    print("listo:", DEST)


if __name__ == "__main__":
    main()
