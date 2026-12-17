"""Tests de contrato para el registry de proveedores LLM (app/llm/).

Nunca pegan a una API real: toda llamada HTTP de CloudLLM va mockeada.
"""

from unittest.mock import MagicMock, patch

import pytest

from app.llm import available_providers, get_llm_provider
from app.llm.local_ollama import LocalOllamaLLM
from app.llm.cloud import CloudLLM


# ---------------------------------------------------------------------------
# Registry / factory
# ---------------------------------------------------------------------------
def test_registry_tiene_local_y_los_proveedores_cloud():
    assert set(available_providers()) == {"local", "anthropic", "openai", "groq", "openrouter", "chatgpt"}


def test_get_llm_provider_local():
    assert isinstance(get_llm_provider("local"), LocalOllamaLLM)


@pytest.mark.parametrize("name", ["anthropic", "openai", "groq", "openrouter"])
def test_get_llm_provider_cloud(name):
    provider = get_llm_provider(name)
    assert isinstance(provider, CloudLLM)
    assert provider.provider == name


def test_get_llm_provider_nombre_invalido_cae_a_local():
    assert isinstance(get_llm_provider("no-existe"), LocalOllamaLLM)
    assert isinstance(get_llm_provider(None), LocalOllamaLLM)
    assert isinstance(get_llm_provider(""), LocalOllamaLLM)


def test_get_llm_provider_cachea_instancia():
    a = get_llm_provider("anthropic")
    b = get_llm_provider("anthropic")
    assert a is b


# ---------------------------------------------------------------------------
# Cada entrada del registry cumple el Protocol
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["local", "anthropic", "openai", "groq", "openrouter"])
def test_proveedor_implementa_la_interfaz_completa(name):
    provider = get_llm_provider(name)
    for method in ("generate", "generate_async", "list_models", "list_models_async",
                   "warmup", "start_warmup_retry_thread", "check_health"):
        assert callable(getattr(provider, method))


# ---------------------------------------------------------------------------
# CloudLLM: proveedor desconocido
# ---------------------------------------------------------------------------
def test_cloud_llm_proveedor_desconocido_lanza():
    with pytest.raises(ValueError):
        CloudLLM("no-existe")


# ---------------------------------------------------------------------------
# CloudLLM: sin API key
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["anthropic", "openai", "groq", "openrouter"])
def test_cloud_llm_check_health_sin_api_key(name):
    with patch("app.llm.cloud.config.get", return_value=""):
        health = CloudLLM(name).check_health()
        assert health["reachable"] is False
        assert health["model_available"] is False
        assert health["error"] is not None


@pytest.mark.parametrize("name", ["anthropic", "openai", "groq"])
def test_cloud_llm_generate_sin_api_key_lanza(name):
    with patch("app.llm.cloud.config.get", return_value=""):
        with pytest.raises(RuntimeError, match="API key"):
            CloudLLM(name).generate("hola")


# ---------------------------------------------------------------------------
# CloudLLM: con API key, llamada HTTP mockeada
# ---------------------------------------------------------------------------
def _mock_config_get(overrides):
    def _get(key):
        return overrides.get(key)
    return _get


def test_cloud_llm_check_health_con_api_key(monkeypatch=None):
    overrides = {"anthropic_api_key": "sk-ant-test", "anthropic_llm_model": None}
    with patch("app.llm.cloud.config.get", side_effect=_mock_config_get(overrides)):
        health = CloudLLM("anthropic").check_health()
        assert health["reachable"] is True
        assert health["model_available"] is True
        assert health["error"] is None


def test_cloud_llm_generate_anthropic_arma_el_request_correcto():
    overrides = {"anthropic_api_key": "sk-ant-test", "anthropic_llm_model": None}
    mock_response = MagicMock()
    mock_response.raise_for_status.return_value = None
    mock_response.json.return_value = {"content": [{"text": "respuesta"}]}

    with patch("app.llm.cloud.config.get", side_effect=_mock_config_get(overrides)):
        with patch("app.llm.cloud.http_post", return_value=mock_response) as post:
            out = CloudLLM("anthropic").generate("hola", system="sos util")

    assert out == "respuesta"
    _, kwargs = post.call_args
    assert kwargs["headers"]["x-api-key"] == "sk-ant-test"
    assert kwargs["json"]["system"] == "sos util"
    assert kwargs["json"]["messages"] == [{"role": "user", "content": "hola"}]


def test_cloud_llm_generate_openai_arma_el_request_correcto():
    overrides = {"openai_api_key": "sk-test", "openai_llm_model": None}
    mock_response = MagicMock()
    mock_response.raise_for_status.return_value = None
    mock_response.json.return_value = {"choices": [{"message": {"content": "respuesta"}}]}

    with patch("app.llm.cloud.config.get", side_effect=_mock_config_get(overrides)):
        with patch("app.llm.cloud.http_post", return_value=mock_response) as post:
            out = CloudLLM("openai").generate("hola", system="sos util")

    assert out == "respuesta"
    _, kwargs = post.call_args
    assert kwargs["headers"]["Authorization"] == "Bearer sk-test"
    assert kwargs["json"]["messages"] == [
        {"role": "system", "content": "sos util"},
        {"role": "user", "content": "hola"},
    ]


def test_cloud_llm_generate_groq_usa_el_formato_openai():
    overrides = {"groq_api_key": "gsk_test", "groq_llm_model": None}
    mock_response = MagicMock()
    mock_response.raise_for_status.return_value = None
    mock_response.json.return_value = {"choices": [{"message": {"content": "ok"}}]}

    with patch("app.llm.cloud.config.get", side_effect=_mock_config_get(overrides)):
        with patch("app.llm.cloud.http_post", return_value=mock_response) as post:
            out = CloudLLM("groq").generate("hola")

    assert out == "ok"
    assert post.call_args.kwargs["headers"]["Authorization"] == "Bearer gsk_test"


def test_cloud_llm_generate_openrouter_headers_y_payload():
    overrides = {
        "openrouter_api_key": "sk-or-v1-test",
        "openrouter_llm_model": "anthropic/claude-3.5-haiku",
    }
    mock_response = MagicMock()
    mock_response.raise_for_status.return_value = None
    mock_response.json.return_value = {"choices": [{"message": {"content": "respuesta or"}}]}

    with patch("app.llm.cloud.config.get", side_effect=_mock_config_get(overrides)):
        with patch("app.llm.cloud.http_post", return_value=mock_response) as post:
            out = CloudLLM("openrouter").generate("hola")

    assert out == "respuesta or"
    headers = post.call_args.kwargs["headers"]
    assert headers["Authorization"] == "Bearer sk-or-v1-test"
    assert headers["HTTP-Referer"] == "https://github.com/franciscoabad-founder/plainspoken"
    assert headers["X-Title"] == "Plainspoken"
    assert post.call_args.kwargs["json"]["model"] == "anthropic/claude-3.5-haiku"


def test_dictation_provider_usa_dictation_llm_provider_si_definido():
    import app.llm_service as llm_service
    with patch("app.llm_service.config.get", side_effect=lambda k: "openrouter" if k == "dictation_llm_provider" else "local"):
        p_dict = llm_service._dictation_provider()
        p_meet = llm_service._meeting_provider()
        assert isinstance(p_dict, CloudLLM)
        assert p_dict.provider == "openrouter"
        assert isinstance(p_meet, LocalOllamaLLM)


def test_cloud_llm_list_models_es_lista_curada_sin_llamada_http():
    with patch("app.llm.cloud.httpx.get") as get, patch("app.llm.cloud.http_post") as post:
        models = CloudLLM("anthropic").list_models()
        assert len(models) > 0
        get.assert_not_called()
        post.assert_not_called()


def test_cloud_llm_warmup_es_no_op_true():
    assert CloudLLM("openai").warmup() is True


def test_cloud_llm_generate_async_anthropic():
    import asyncio

    overrides = {"anthropic_api_key": "sk-ant-test", "anthropic_llm_model": None}

    class _FakeAsyncClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            resp = MagicMock()
            resp.raise_for_status.return_value = None
            resp.json.return_value = {"content": [{"text": "async ok"}]}
            return resp

    with patch("app.llm.cloud.config.get", side_effect=_mock_config_get(overrides)):
        with patch("app.llm.cloud.httpx.AsyncClient", _FakeAsyncClient):
            out = asyncio.run(CloudLLM("anthropic").generate_async("hola"))

    assert out == "async ok"
