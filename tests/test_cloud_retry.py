"""El proveedor LLM cloud reintenta ante 429/5xx en vez de tirar la minuta.

Motivo: la recuperacion de reuniones fallo con 429 Too Many Requests de Groq;
un rate limit transitorio no debe perder la minuta de una reunion."""
from unittest.mock import MagicMock, patch

import httpx
import pytest

from app.llm.cloud import CloudLLM
import config


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setattr(config, "get", lambda k, d=None: {
        "groq_api_key": "test-key",
        "groq_llm_model": "openai/gpt-oss-120b",
    }.get(k, d))


def _resp(status, text="ok"):
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    body = {"choices": [{"message": {"content": text}}]}
    return httpx.Response(status, json=body, request=req,
                          headers={"Retry-After": "0"})


def test_reintenta_tras_429_y_devuelve_ok(monkeypatch):
    llm = CloudLLM("groq")
    calls = []

    def fake_post(url, **kw):
        calls.append(1)
        return _resp(429) if len(calls) < 3 else _resp(200, "minuta final")

    monkeypatch.setattr("app.llm.cloud.http_post", fake_post)
    monkeypatch.setattr("app.llm.cloud.time.sleep", lambda s: None)
    out = llm.generate("prompt")
    assert out == "minuta final"
    assert len(calls) == 3


def test_se_rinde_tras_agotar_reintentos(monkeypatch):
    llm = CloudLLM("groq")
    monkeypatch.setattr("app.llm.cloud.http_post", lambda url, **kw: _resp(429))
    monkeypatch.setattr("app.llm.cloud.time.sleep", lambda s: None)
    with pytest.raises(httpx.HTTPStatusError):
        llm.generate("prompt")


def test_no_reintenta_error_4xx_no_transitorio(monkeypatch):
    llm = CloudLLM("groq")
    calls = []
    monkeypatch.setattr("app.llm.cloud.http_post", lambda url, **kw: calls.append(1) or _resp(400))
    monkeypatch.setattr("app.llm.cloud.time.sleep", lambda s: None)
    with pytest.raises(httpx.HTTPStatusError):
        llm.generate("prompt")
    assert len(calls) == 1
