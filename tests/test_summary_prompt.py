"""Tests del armado del prompt de minuta (plantillas + focus + notas)."""

import pytest

import config
from app import llm_service


@pytest.fixture
def prompts(tmp_path, monkeypatch):
    """Directorio de prompts aislado, para no depender de los del repo."""
    monkeypatch.setattr(config, "PROMPTS_DIR", tmp_path)
    return tmp_path


def test_usa_la_plantilla_por_defecto(prompts):
    (prompts / "minuta.txt").write_text("Minuta de: {transcript}", encoding="utf-8")
    out = llm_service._build_summary_prompt("lo que se dijo")
    assert out == "Minuta de: lo que se dijo"


def test_usa_la_plantilla_pedida(prompts):
    (prompts / "minuta.txt").write_text("default {transcript}", encoding="utf-8")
    (prompts / "minuta_1a1.txt").write_text("uno a uno: {transcript}", encoding="utf-8")
    out = llm_service._build_summary_prompt("X", template_name="minuta_1a1")
    assert out == "uno a uno: X"


def test_plantilla_inexistente_cae_a_la_default(prompts):
    (prompts / "minuta.txt").write_text("default {transcript}", encoding="utf-8")
    out = llm_service._build_summary_prompt("X", template_name="minuta_no_existe")
    assert out == "default X"


def test_sin_ningun_archivo_usa_el_fallback_interno(prompts):
    out = llm_service._build_summary_prompt("X")
    assert "X" in out
    assert "Markdown" in out


def test_focus_se_anexa_si_la_plantilla_no_lo_declara(prompts):
    (prompts / "minuta.txt").write_text("Resume: {transcript}", encoding="utf-8")
    out = llm_service._build_summary_prompt("X", focus="decidir arquitectura")
    assert "decidir arquitectura" in out


def test_focus_no_se_duplica_si_la_plantilla_lo_declara(prompts):
    (prompts / "minuta.txt").write_text("Foco {focus}. Texto {transcript}", encoding="utf-8")
    out = llm_service._build_summary_prompt("X", focus="cerrar el trato")
    assert out.count("cerrar el trato") == 1


def test_notas_se_anexan_si_la_plantilla_no_las_declara(prompts):
    (prompts / "minuta.txt").write_text("Resume: {transcript}", encoding="utf-8")
    out = llm_service._build_summary_prompt("X", notes="- subir precios")
    assert "- subir precios" in out
    assert "esqueleto" in out  # la instruccion de priorizarlas


def test_notas_no_se_duplican_si_la_plantilla_las_declara(prompts):
    (prompts / "minuta.txt").write_text("Notas {notes} / Texto {transcript}", encoding="utf-8")
    out = llm_service._build_summary_prompt("X", notes="- subir precios")
    assert out.count("- subir precios") == 1


def test_placeholders_vacios_no_quedan_crudos(prompts):
    (prompts / "minuta.txt").write_text(
        "F:{focus} N:{notes} T:{transcript}", encoding="utf-8"
    )
    out = llm_service._build_summary_prompt("X")
    assert "{focus}" not in out
    assert "{notes}" not in out
    assert "{transcript}" not in out
    # Sin notas, el hueco se llena explicitamente en vez de quedar en blanco.
    assert "no tomo notas" in out


def test_list_summary_templates_ordena_la_default_primero(prompts):
    (prompts / "minuta_standup.txt").write_text("x", encoding="utf-8")
    (prompts / "minuta.txt").write_text("x", encoding="utf-8")
    (prompts / "cleanup.txt").write_text("x", encoding="utf-8")

    names = [t["name"] for t in config.list_summary_templates()]
    assert names[0] == "minuta"
    assert "minuta_standup" in names
    assert "cleanup" not in names


def test_list_summary_templates_etiqueta_las_del_usuario(prompts):
    (prompts / "minuta.txt").write_text("x", encoding="utf-8")
    (prompts / "minuta_junta_directiva.txt").write_text("x", encoding="utf-8")

    labels = {t["name"]: t["label"] for t in config.list_summary_templates()}
    assert labels["minuta_junta_directiva"] == "Junta directiva"
