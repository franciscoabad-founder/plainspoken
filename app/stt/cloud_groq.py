"""
Plainspoken - Proveedor STT en la nube (Groq, API compatible con OpenAI Whisper).

Pensado para gente sin GPU: transcribe contra la API de Groq en vez del
faster-whisper local. Groq porque es rapida, barata y su endpoint es
compatible con el formato de OpenAI (multipart, /audio/transcriptions).

Lo que se pierde respecto al proveedor local (documentado, no escondido):
- Sin hotwords reales: Groq no tiene un mecanismo equivalente al `hotwords`
  de faster-whisper. Se manda el vocabulario confirmado como `prompt` de
  Whisper (biasing suave, ver _vocab_prompt), que no es lo mismo pero ayuda.
- Sin filtrado por confianza de segmento: la API no expone `no_speech_prob`/
  `avg_logprob` por segmento como faster-whisper, asi que
  `_strip_known_hallucinations`/`_collapse_repetitions` (limpieza de texto,
  no de segmentos) son la unica defensa contra alucinaciones aca.
- Sin control de VAD: el filtrado de silencio lo decide el servicio, no
  `vad_parameters`.
- El audio SI sale de esta maquina hacia la API de Groq. Es la contrapartida
  explicita de no necesitar GPU - por eso sigue siendo opt-in, nunca default.
"""

import tempfile
import time
import wave
from pathlib import Path

import httpx

from app.stt import hallucination
from app.llm import cloud as _cloud
import numpy as np

import config

GROQ_TRANSCRIBE_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
DEFAULT_MODEL = "whisper-large-v3-turbo"

# Mismo umbral que el proveedor local: audio mas corto que esto no tiene nada
# real que transcribir y solo genera alucinaciones.
MIN_AUDIO_SECONDS = 0.3


def _api_key() -> str:
    return (config.get("groq_api_key") or "").strip()


def _model_name() -> str:
    return config.get("groq_stt_model") or DEFAULT_MODEL


# Limite de archivo en Groq: 25 MB maximo.
# Para evitar 413 Payload Too Large, troceamos cualquier audio > 18 MB.
MAX_CHUNK_BYTES = 18 * 1024 * 1024


# Dictado push-to-talk: presupuesto de tiempo propio (las reuniones/watcher
# conservan 180 s x 4 intentos). total = DICT_BASE_SECONDS + DICT_PER_AUDIO_SECOND
# por segundo de audio; conexion 3 s; como mucho 1 reintento. Si Groq falla, el
# dictado cae al Whisper local (ver whisper_service.transcribe_audio).
DICT_BASE_SECONDS = 8.0
DICT_PER_AUDIO_SECOND = 0.15
DICT_CONNECT_SECONDS = 3.0
# El prompt de Whisper admite ~224 tokens; 480 chars de nombres propios entran.
PROMPT_MAX_CHARS = 480


def _vocab_prompt() -> str:
    """Vocabulario confirmado como `prompt` de Whisper (nombres propios que
    el usuario ya corrigio). "" si no hay o esta apagado
    (groq_stt_prompt_enabled=false). Nunca lanza."""
    try:
        if config.get("groq_stt_prompt_enabled") is False:
            return ""
        from app import vocabulary
        terms = (vocabulary.get_hotwords() or "").strip()
    except Exception:
        return ""
    if len(terms) <= PROMPT_MAX_CHARS:
        return terms
    cut = terms[:PROMPT_MAX_CHARS]
    if ", " in cut:
        cut = cut[:cut.rindex(", ")]
    return cut


def _wav_seconds(path: str) -> float:
    try:
        with wave.open(path, "rb") as wf:
            return wf.getnframes() / float(wf.getframerate())
    except Exception:
        try:
            return max(0.0, (Path(path).stat().st_size - 44) / 32000.0)
        except OSError:
            return 0.0


def dictation_budget(audio_seconds: float) -> float:
    return DICT_BASE_SECONDS + DICT_PER_AUDIO_SECOND * max(0.0, audio_seconds)


def _post_dictation(files: dict, data: dict, api_key: str, budget: float) -> dict:
    """Un POST con presupuesto total `budget` s y a lo sumo 1 reintento (error
    de red o 5xx). Un 429 NO se reintenta: sube para que el dictado use el
    Whisper local en vez de esperar."""
    deadline = time.monotonic() + budget
    last_exc: Exception | None = None
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining <= 0.5:
            break
        timeout = httpx.Timeout(remaining, connect=min(DICT_CONNECT_SECONDS, remaining))
        try:
            resp = _cloud.http_post(
                GROQ_TRANSCRIBE_URL,
                headers={"Authorization": f"Bearer {api_key}"},
                files=files, data=data, timeout=timeout,
            )
        except httpx.TransportError as e:
            last_exc = e
            print(f"[Groq STT] Dictado: error de red ({type(e).__name__}: {e}), "
                  f"intento {attempt + 1}/2")
            continue
        if resp.status_code in (500, 502, 503, 504) and attempt == 0:
            print(f"[Groq STT] Dictado: {resp.status_code}, reintento unico")
            continue
        resp.raise_for_status()
        return resp.json()
    if last_exc is not None:
        raise last_exc
    raise TimeoutError(f"Groq STT: presupuesto de {budget:.1f}s agotado")


def _post_single_chunk(file_path: str, language: str | None, budget: float | None = None) -> dict:
    """POST un archivo WAV individual a Groq y devuelve verbose_json.
    `budget` (segundos) activa el modo dictado: timeouts cortos, 1 reintento."""
    api_key = _api_key()
    if not api_key:
        raise RuntimeError("Falta la API key de Groq (Settings -> Proveedores)")

    # Bytes en memoria (no file object): los reintentos y el reintento
    # transparente del pool keep-alive reenvian el mismo body sin rebobinar.
    audio = Path(file_path).read_bytes()
    files = {"file": (Path(file_path).name, audio, "audio/wav")}
    data = {
        "model": _model_name(),
        "response_format": "verbose_json",
    }
    if language:
        data["language"] = language
    prompt = _vocab_prompt()
    if prompt:
        data["prompt"] = prompt

    if budget is not None:
        return _post_dictation(files, data, api_key, budget)

    _RETRY = {429, 500, 502, 503, 504}
    resp = None
    for attempt in range(4):
        try:
            resp = _cloud.http_post(
                GROQ_TRANSCRIBE_URL,
                headers={"Authorization": f"Bearer {api_key}"},
                files=files,
                data=data,
                timeout=180.0,
            )
        except httpx.TransportError as e:
            # Corte de red o de Groq a mitad de un chunk ("Server
            # disconnected without sending a response", "The read operation
            # timed out"). Sin este reintento UN solo chunk caido tiraba la
            # transcripcion entera de una reunion de 2h (reuniones 191 y
            # 192, 14-oct-2026).
            if attempt >= 3:
                raise
            wait = float(2 ** (attempt + 1))
            print(f"[Groq STT] Error de red ({type(e).__name__}: {e}), "
                  f"reintento {attempt+1}/4 en {wait:.0f}s")
            time.sleep(wait)
            continue
        if resp.status_code in _RETRY and attempt < 3:
            ra = resp.headers.get("Retry-After")
            try:
                wait = min(float(ra), 30.0) if ra else float(2 ** attempt)
            except ValueError:
                wait = float(2 ** attempt)
            print(f"[Groq STT] {resp.status_code}, reintento {attempt+1}/4 en {wait:.1f}s")
            time.sleep(wait)
            continue
        break
    resp.raise_for_status()
    return resp.json()


def _transcode_to_wav(src_path: str) -> str:
    """Decodifica cualquier audio (mp3, m4a, ogg, opus...) a un WAV temporal
    16 kHz mono 16-bit usando ffmpeg via pydub. Devuelve la ruta del WAV nuevo
    (el caller la borra). Convertir a 16 kHz mono ademas achica el archivo
    ~10x, asi un mp3 del celular de 176 MB queda troceable sin reventar RAM."""
    from pydub import AudioSegment
    seg = AudioSegment.from_file(src_path)
    seg = seg.set_frame_rate(16000).set_channels(1).set_sample_width(2)
    wav_tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    wav_tmp.close()
    seg.export(wav_tmp.name, format="wav")
    return wav_tmp.name


def _ensure_wav_for_chunking(file_path: str) -> tuple[str, bool]:
    """Devuelve (ruta_wav, es_temporal) lista para trocear con wave.open().

    Si el archivo ya es un WAV valido lo usa tal cual (es_temporal=False). Si no
    (mp3/m4a/ogg del celular), lo transcodea a WAV y devuelve es_temporal=True.
    Antes esto no existia: el troceo abria wave.open() sobre el mp3 directamente
    y moria con 'file does not start with RIFF id' (reunion 125, 2026-09-07)."""
    try:
        with wave.open(file_path, "rb") as _wf:
            _wf.getnframes()
        return file_path, False
    except (wave.Error, EOFError):
        return _transcode_to_wav(file_path), True


def _post_transcription(file_path: str, language: str | None, budget: float | None = None) -> dict:
    """POST a Groq, devuelve el JSON verbose (incluye 'text', 'duration' y
    'segments' con timestamps). Si el archivo excede MAX_CHUNK_BYTES, lo divide
    en trozos secuenciales, los transcribe por separado y recombina los segmentos."""
    import os
    p = Path(file_path)
    file_size = p.stat().st_size if p.exists() else 0

    kw = {"budget": budget} if budget is not None else {}
    if file_size <= MAX_CHUNK_BYTES:
        return _post_single_chunk(file_path, language, **kw)

    # El archivo excede el limite seguro: trocear por muestras de audio.
    # Un archivo no-WAV (mp3/m4a) hay que transcodearlo antes: wave.open() solo
    # lee RIFF/WAV.
    print(f"[Groq STT] Archivo grande ({file_size / (1024*1024):.1f} MB) > 18MB, dividiendo en chunks...")
    chunk_source, source_is_temp = _ensure_wav_for_chunking(file_path)

    try:
        return _chunk_wav_and_transcribe(chunk_source, language, **kw)
    finally:
        if source_is_temp:
            try:
                os.unlink(chunk_source)
            except OSError:
                pass


def _chunk_wav_and_transcribe(file_path: str, language: str | None,
                              budget: float | None = None) -> dict:
    """Trocea un WAV grande en pedazos < MAX_CHUNK_BYTES y los transcribe en
    paralelo (stt_parallel_chunks, default 3). El offset de cada pedazo sale
    de su posicion en muestras, no de la duracion que devuelve la API, asi el
    orden y los tiempos no dependen de que termine primero."""
    import os
    from concurrent.futures import ThreadPoolExecutor

    with wave.open(file_path, "rb") as wf:
        n_channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
        n_frames = wf.getnframes()
        total_duration = n_frames / float(framerate)

        # Cuantos frames entran en MAX_CHUNK_BYTES segun el formato REAL del
        # archivo (un WAV estereo a 44.1kHz con el calculo viejo de 16kHz mono
        # salia de ~105 MB y volvia el 413).
        bytes_per_frame = max(1, n_channels * sampwidth)
        chunk_frames = max(1, int(MAX_CHUNK_BYTES / bytes_per_frame))
        chunks = []  # (start_frame, path)
        current_frame = 0
        while current_frame < n_frames:
            take = min(chunk_frames, n_frames - current_frame)
            raw_frames = wf.readframes(take)
            tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
            tmp.close()
            with wave.open(tmp.name, "wb") as cw:
                cw.setnchannels(n_channels)
                cw.setsampwidth(sampwidth)
                cw.setframerate(framerate)
                cw.writeframes(raw_frames)
            chunks.append((current_frame, tmp.name))
            current_frame += take

    try:
        workers = max(1, int(config.get("stt_parallel_chunks") or 3))
    except (TypeError, ValueError):
        workers = 3
    try:
        with ThreadPoolExecutor(max_workers=min(workers, len(chunks))) as ex:
            kw = {"budget": budget} if budget is not None else {}
            results = list(ex.map(lambda c: _post_single_chunk(c[1], language, **kw), chunks))
    finally:
        for _, path in chunks:
            try:
                os.unlink(path)
            except OSError:
                pass

    combined_segments = []
    combined_text_parts = []
    for (start_frame, _), sub_res in zip(chunks, results):
        offset = start_frame / float(framerate)
        sub_text = (sub_res.get("text") or "").strip()
        if sub_text:
            combined_text_parts.append(sub_text)
        for sg in sub_res.get("segments", []):
            combined_segments.append({
                "id": len(combined_segments),
                "start": round(sg.get("start", 0.0) + offset, 2),
                "end": round(sg.get("end", 0.0) + offset, 2),
                "text": sg.get("text", ""),
                "no_speech_prob": sg.get("no_speech_prob"),
                "avg_logprob": sg.get("avg_logprob"),
            })
    return {
        "text": " ".join(combined_text_parts),
        "duration": total_duration,
        "segments": combined_segments,
    }


def transcribe_file(audio_path: str | Path, language: str | None = None,
                    dictation: bool = False) -> tuple[str, float]:
    """`dictation=True`: timeouts cortos + 1 reintento (push-to-talk); si falla
    levanta y el llamador (whisper_service) cae al Whisper local."""
    lang = language or config.get("language")

    try:
        with wave.open(str(audio_path), "rb") as wf:
            wav_duration = wf.getnframes() / float(wf.getframerate())
        if wav_duration < MIN_AUDIO_SECONDS:
            print(f"[Groq STT] Salteado: {wav_duration:.2f}s por debajo del minimo")
            return "", wav_duration
    except Exception:
        pass  # no es WAV o no se pudo leer el header; que lo intente la API igual

    # Sin voz real no se llama a la API: soltar el hotkey sin hablar daba
    # "Gracias." / "¡Suscríbete al canal!" inventados por Whisper.
    voiced = hallucination.voiced_seconds_wav(str(audio_path))
    if voiced is not None and voiced < hallucination.MIN_VOICED_SECONDS:
        try:
            with wave.open(str(audio_path), "rb") as wf:
                dur = wf.getnframes() / float(wf.getframerate())
        except Exception:
            dur = 0.0
        print(f"[Groq STT] Salteado: sin voz ({voiced:.2f}s con voz en {dur:.1f}s)")
        return "", dur

    from app.stt import lang as stt_lang
    auto = stt_lang.is_auto(lang)
    budget = dictation_budget(_wav_seconds(str(audio_path))) if dictation else None
    start = time.time()
    result = _post_transcription(str(audio_path), None if auto else lang, budget)
    if auto and stt_lang.needs_retry(result.get("language")):
        print(f"[Groq STT] Idioma detectado {result.get('language')!r} fuera de "
              f"{sorted(stt_lang.allowed())}: reintento con {stt_lang.fallback()!r}")
        result = _post_transcription(str(audio_path), stt_lang.fallback(), budget)
    elapsed = time.time() - start

    duration = float(result.get("duration") or 0.0)
    segments = result.get("segments") or []
    if segments:
        kept = [sg for sg in segments if hallucination.keep_segment(sg)]
        if len(kept) != len(segments):
            print(f"[Groq STT] {len(segments) - len(kept)} segmento(s) sin habla descartados")
        text = " ".join((sg.get("text") or "").strip() for sg in kept).strip()
    else:
        text = (result.get("text") or "").strip()
    text = hallucination.strip_known(text, duration, voiced)
    print(f"[Groq STT] Transcrito {duration:.1f}s de audio en {elapsed:.1f}s")
    return text, duration


def transcribe_array(samples: np.ndarray, sample_rate: int = 16000,
                     language: str | None = None, beam_size: int = 1) -> str:
    if samples is None or len(samples) < int(sample_rate * MIN_AUDIO_SECONDS):
        return ""

    tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    tmp.close()
    try:
        with wave.open(tmp.name, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(samples.astype(np.int16).tobytes())
        text, _duration = transcribe_file(tmp.name, language)
        return text
    finally:
        try:
            import os
            os.unlink(tmp.name)
        except OSError:
            pass


def transcribe_stereo(audio_path: str | Path, mic_label: str = "Yo",
                      system_label: str = "Participante",
                      language: str | None = None) -> tuple[str, float]:
    """Reunion estereo: anti-eco (alineacion + AEC3), diarizacion del canal
    sistema, STT de cada canal con Groq y armado del transcript. Ver
    app/meeting_pipeline.py."""
    from app import meeting_pipeline

    lang = language or config.get("language")
    st = meeting_pipeline.read_stereo(str(audio_path))
    if st is None:
        return transcribe_file(audio_path, language)
    mic, system, sr = st

    def _mono(path: str):
        res = _post_transcription(path, lang)
        return res.get("segments") or [], float(res.get("duration") or 0.0)

    start = time.time()
    text, duration, _info = meeting_pipeline.transcribe_stereo_samples(
        mic, system, sr, _mono, mic_label, system_label)
    print(f"[Groq STT] Estereo transcrito ({duration:.1f}s) en {time.time() - start:.1f}s")
    return text, duration


def is_ready() -> bool:
    return bool(_api_key())


def ensure_ready_async() -> bool:
    # No hay nada que "cargar" para un proveedor en la nube - la API key ya
    # esta o no esta. Nunca arranca una carga en background.
    return False


def wait_until_ready(timeout: float | None = None) -> bool:
    return is_ready()


def get_state() -> dict:
    ready = is_ready()
    return {
        "ready": ready,
        "loading": False,
        "error": None if ready else "Falta la API key de Groq (Settings)",
        "model": _model_name(),
        "device": "cloud (Groq)",
        "idle_seconds": None,
    }


class GroqSTT:
    """Adaptador STTProvider: mismo patron que LocalWhisperSTT, delega a las
    funciones de modulo de arriba."""

    def transcribe_file(self, audio_path, language: str | None = None) -> tuple[str, float]:
        return transcribe_file(audio_path, language)

    def transcribe_array(self, samples, sample_rate: int = 16000,
                         language: str | None = None, beam_size: int = 1) -> str:
        return transcribe_array(samples, sample_rate, language, beam_size)

    def transcribe_stereo(self, audio_path, mic_label: str = "Yo",
                          system_label: str = "Participante",
                          language: str | None = None) -> tuple[str, float]:
        return transcribe_stereo(audio_path, mic_label, system_label, language)

    def is_ready(self) -> bool:
        return is_ready()

    def ensure_ready_async(self) -> bool:
        return ensure_ready_async()

    def wait_until_ready(self, timeout: float | None = None) -> bool:
        return wait_until_ready(timeout)

    def get_state(self) -> dict:
        return get_state()
