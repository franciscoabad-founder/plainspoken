"""Regresion: minutas de reuniones largas fallaban con 413 Payload Too Large.

Bug real (reunion 124, 2026-09-07): generate_summary mandaba el transcript
completo (32k+ chars) a Groq /chat/completions en un solo request y el modelo
respondia 413. El error se tragaba con `except: pass` en web/api.py, la reunion
quedaba 'completed' sin minuta y nunca llegaba con resumen al brain.

Fix: si el transcript excede un presupuesto seguro, generate_summary trocea
(map) y combina (reduce) en vez de mandar todo de una.
"""
import pytest

from app import llm_service


@pytest.fixture(autouse=True)
def _presupuesto_groq(monkeypatch):
    # Estos tests prueban el troceo con el limite de Groq; no deben depender
    # de que settings.json tenga llm_provider=chatgpt (presupuesto 120k).
    monkeypatch.setattr(llm_service, "_summary_budget", lambda: llm_service.SUMMARY_MAX_CHARS)


class _FakeProvider:
    def __init__(self):
        self.calls = []

    def generate(self, prompt, system=""):
        self.calls.append(prompt)
        return f"resumen-{len(self.calls)}"


def _use_fake(monkeypatch):
    fake = _FakeProvider()
    monkeypatch.setattr(llm_service, "_provider", lambda: fake)
    monkeypatch.setattr(llm_service, "_meeting_provider", lambda: fake)
    return fake


def test_transcript_corto_una_sola_llamada(monkeypatch):
    fake = _use_fake(monkeypatch)
    out = llm_service.generate_summary("reunion corta y normal")
    assert len(fake.calls) == 1
    assert out == "resumen-1"


def test_transcript_gigante_hace_map_reduce(monkeypatch):
    fake = _use_fake(monkeypatch)
    huge = "palabra " * 20000  # ~140k chars, muy por encima del presupuesto
    out = llm_service.generate_summary(huge)
    # map (varios chunks) + reduce (1 combine) => mas de una llamada
    assert len(fake.calls) > 1
    # el ultimo prompt es el de combinar los resumenes parciales
    assert "resumen-1" in fake.calls[-1] or "parcial" in fake.calls[-1].lower()
    assert out == f"resumen-{len(fake.calls)}"


def test_umbral_expuesto():
    assert isinstance(llm_service.SUMMARY_MAX_CHARS, int)
    assert llm_service.SUMMARY_MAX_CHARS > 1000


def test_parciales_largos_se_condensan_antes_del_reduce(monkeypatch):
    """Reunion 200 (1h35): los parciales juntos pasaban el limite y el reduce
    devolvia 413. Ahora se condensan hasta entrar."""
    calls = []

    class Verbose:
        def generate(self, prompt, system=""):
            calls.append(prompt)
            return "x" * 5000  # cada parcial es largo

    monkeypatch.setattr(llm_service, "_provider", lambda: Verbose())
    monkeypatch.setattr(llm_service, "_meeting_provider", lambda: Verbose())
    huge = "palabra " * 20000
    llm_service.generate_summary(huge)
    reduce_prompt = calls[-1]
    assert "UNA sola minuta" in reduce_prompt
    # El reduce final nunca manda mas que el presupuesto + la plantilla.
    assert len(reduce_prompt) < llm_service.SUMMARY_MAX_CHARS + 6000
    assert any("Condensalos" in c for c in calls)


def test_con_chatgpt_una_reunion_larga_va_en_una_sola_llamada(monkeypatch):
    monkeypatch.setattr(llm_service, "_summary_budget", lambda: llm_service.CHATGPT_SUMMARY_MAX_CHARS)
    fake = _use_fake(monkeypatch)
    llm_service.generate_summary("palabra " * 12000)  # ~96k chars
    assert len(fake.calls) == 1
