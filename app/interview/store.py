"""Las entrevistas viven como archivos en `data/interviews/<id>/`, en este equipo."""

from __future__ import annotations

import json
import re
import shutil
import uuid
from datetime import datetime
from pathlib import Path

import config
from app.interview.engine import Turn

_ID = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{6}$")


def root() -> Path:
    return config.BASE_DIR / "data" / "interviews"


def new_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]


def folder(interview_id: str) -> Path:
    if not _ID.match(interview_id):
        raise KeyError(interview_id)
    return root() / interview_id


def save(meta: dict, turns: list[Turn]) -> None:
    d = folder(meta["id"])
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / "interview.json.tmp"
    tmp.write_text(json.dumps({"meta": meta, "turns": [t.to_dict() for t in turns]}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    tmp.replace(d / "interview.json")


def load(interview_id: str) -> tuple[dict, list[Turn]]:
    path = folder(interview_id) / "interview.json"
    if not path.exists():
        raise KeyError(interview_id)
    data = json.loads(path.read_text(encoding="utf-8"))
    return data["meta"], [Turn(**t) for t in data["turns"]]


def list_all() -> list[dict]:
    if not root().exists():
        return []
    metas = []
    for p in root().glob("*/interview.json"):
        try:
            metas.append(json.loads(p.read_text(encoding="utf-8"))["meta"])
        except (OSError, ValueError, KeyError):
            continue
    return sorted(metas, key=lambda m: m["created_at"], reverse=True)


def write_file(interview_id: str, name: str, content: str) -> Path:
    path = folder(interview_id) / name
    path.write_text(content, encoding="utf-8")
    return path


def delete(interview_id: str) -> None:
    shutil.rmtree(folder(interview_id), ignore_errors=True)
