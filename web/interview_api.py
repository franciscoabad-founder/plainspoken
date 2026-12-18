"""Endpoints de las entrevistas con IA. Todo queda en `data/interviews/`; nada sale sin que la persona lo pida."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import config
from app.interview import engine, outputs, store
from app.interview import script as S
from app.interview.engine import State, Turn

router = APIRouter(prefix="/api/interviews", tags=["interviews"])

MIN_ANSWERS_TO_FINISH = 3
_locks: dict[str, asyncio.Lock] = {}


def _lock(interview_id: str) -> asyncio.Lock:
    return _locks.setdefault(interview_id, asyncio.Lock())


def _provider():
    from app.llm import get_llm_provider
    return get_llm_provider(config.get("llm_provider"))


async def _llm(system: str, user: str) -> str:
    return await _provider().generate_async(user, system=system)


def _generation_provider():
    """El mapa es un JSON largo: los proveedores en la nube cortan la salida por defecto, asi que aqui se pide un tope
    mayor y, donde existe, modo JSON. El local y ChatGPT usan el proveedor normal."""
    name = config.get("llm_provider")
    if name in ("openai", "groq", "openrouter", "anthropic"):
        from app.llm.cloud import CloudLLM
        extra: dict = {"max_tokens": 12000}
        if name != "anthropic":
            extra["response_format"] = {"type": "json_object"}
        return CloudLLM(name, extra_body=extra)
    return _provider()


async def _llm_long(system: str, user: str) -> str:
    try:
        return await _generation_provider().generate_async(user, system=system)
    except Exception as e:
        # Un modelo que rechaza el modo JSON o el tope: se reintenta con el proveedor normal.
        print(f"[Interview] Generacion con opciones largas fallo ({type(e).__name__}); reintento normal")
        return await _llm(system, user)


async def _follow_up(system: str, user: str) -> str | None:
    try:
        return await _llm(system, user)
    except Exception as e:  # el modelo es opcional: sin el, sigue el guion
        print(f"[Interview] Repregunta del modelo no disponible: {type(e).__name__}")
        return None


def _load(interview_id: str) -> tuple[dict, list[Turn]]:
    try:
        return store.load(interview_id)
    except KeyError:
        raise HTTPException(404, "Entrevista no encontrada")


def _append_prompt(meta: dict, turns: list[Turn], prompt: engine.Prompt) -> Turn:
    t = Turn(seq=len(turns) + 1, speaker="agent", text=prompt.text, key=prompt.key, section=prompt.section)
    turns.append(t)
    meta["done"] = prompt.done
    return t


def _view(meta: dict, turns: list[Turn]) -> dict:
    return {"meta": meta, "turns": [t.to_dict() for t in turns], "folder": str(store.folder(meta["id"]))}


class CreateInterview(BaseModel):
    language: Literal["es", "en"] = "es"
    person: str | None = Field(None, max_length=60)


class Answer(BaseModel):
    text: str = Field(..., min_length=1, max_length=6000)
    sensitive: bool = False


@router.get("/info")
async def info():
    """Para el aviso de privacidad de la pantalla: a donde van las repreguntas y los entregables."""
    provider = config.get("llm_provider") or "local"
    return {"llm_provider": provider, "leaves_this_pc": provider != "local",
            "brain_configured": bool((config.get("brain_webhook_url") or "").strip())}


@router.get("")
async def list_interviews():
    return store.list_all()


@router.post("")
async def create_interview(data: CreateInterview):
    now = datetime.now()
    title = (f"Entrevista {now:%Y-%m-%d %H:%M}" if data.language == "es" else f"Interview {now:%Y-%m-%d %H:%M}")
    meta = {"id": store.new_id(), "title": title, "language": data.language, "person": (data.person or "").strip(),
            "created_at": now.isoformat(timespec="seconds"), "status": "open", "done": False,
            "synced_to_brain": False}
    turns: list[Turn] = []
    first = engine.next_scripted(State(data.language, turns))
    _append_prompt(meta, turns, first)
    turns[0].text = f"{S.INTRO[data.language]} {turns[0].text}"
    store.save(meta, turns)
    return {**_view(meta, turns), "intro": S.INTRO[data.language]}


@router.get("/{interview_id}")
async def get_interview(interview_id: str):
    meta, turns = _load(interview_id)
    view = _view(meta, turns)
    result = store.folder(interview_id) / "processes.json"
    if result.exists():
        view["result"] = json.loads(result.read_text(encoding="utf-8"))
        view["notes_markdown"] = (store.folder(interview_id) / "notes.md").read_text(encoding="utf-8")
    return view


@router.post("/{interview_id}/answer")
async def answer(interview_id: str, data: Answer):
    async with _lock(interview_id):
        meta, turns = _load(interview_id)
        if meta["status"] != "open":
            raise HTTPException(400, "La entrevista ya terminó")
        if not turns or turns[-1].speaker != "agent":
            raise HTTPException(409, "Falta una pregunta pendiente")
        turns.append(Turn(seq=len(turns) + 1, speaker="employee", text=data.text.strip(), sensitive=data.sensitive))
        # La repregunta del modelo solo se pide si la persona esta usando uno; sin modelo sigue el guion.
        prompt = await engine.next_prompt(State(meta["language"], turns), _follow_up)
        _append_prompt(meta, turns, prompt)
        store.save(meta, turns)
        return _view(meta, turns)


@router.post("/{interview_id}/finish")
async def finish(interview_id: str):
    async with _lock(interview_id):
        meta, turns = _load(interview_id)
        answers = sum(1 for t in turns if t.speaker == "employee")
        if answers < MIN_ANSWERS_TO_FINISH:
            raise HTTPException(400, f"Responde al menos {MIN_ANSWERS_TO_FINISH} preguntas antes de terminar")
        # La transcripcion se guarda primero: si el modelo falla, no se pierde nada.
        store.write_file(interview_id, "transcript.md", outputs.transcript_markdown(meta, turns))
        try:
            result = await outputs.generate(turns, meta["language"], _llm_long)
        except outputs.InvalidOutput as e:
            raise HTTPException(502, f"El modelo no devolvió un mapa válido ({e}). La transcripción quedó guardada; "
                                     "puedes volver a intentarlo.")
        except Exception as e:
            raise HTTPException(503, f"No se pudo usar el modelo de lenguaje ({type(e).__name__}). "
                                     "Revisa Settings; la transcripción quedó guardada.")
        notes_md = outputs.notes_markdown(meta, result)
        store.write_file(interview_id, "notes.md", notes_md)
        store.write_file(interview_id, "processes.json", json.dumps(result, ensure_ascii=False, indent=1))
        for i, p in enumerate(result["processes"], 1):
            store.write_file(interview_id, f"process-{i}.mmd", outputs.to_mermaid(p))
        meta["status"] = "done"
        store.save(meta, turns)
        return {**_view(meta, turns), "result": result, "notes_markdown": notes_md}


@router.post("/{interview_id}/send-to-brain")
async def send_to_brain(interview_id: str):
    """Solo cuando la persona lo pide: manda las notas al webhook de SU base de conocimiento."""
    meta, turns = _load(interview_id)
    notes = store.folder(interview_id) / "notes.md"
    if meta["status"] != "done" or not notes.exists():
        raise HTTPException(400, "Termina la entrevista antes de enviarla")
    webhook = (config.get("brain_webhook_url") or "").strip()
    if not webhook:
        raise HTTPException(400, "No hay un webhook configurado (Settings, brain_webhook_url)")
    from app import brain_sync
    payload = {"id": meta["id"], "title": meta["title"], "date": meta["created_at"], "source": "interview",
               "minuta": notes.read_text(encoding="utf-8"),
               "transcript": (store.folder(interview_id) / "transcript.md").read_text(encoding="utf-8"),
               "focus": "", "participants": [], "duration_minutes": 0}
    ok = await asyncio.to_thread(brain_sync._do_post, webhook, payload)
    if not ok:
        raise HTTPException(502, "El webhook no respondió. Revisa la dirección y el secreto.")
    meta["synced_to_brain"] = True
    store.save(meta, turns)
    return {"ok": True}


@router.delete("/{interview_id}")
async def delete_interview(interview_id: str):
    _load(interview_id)
    store.delete(interview_id)
    _locks.pop(interview_id, None)
    return {"ok": True}
