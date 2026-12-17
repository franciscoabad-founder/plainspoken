"""El stylesheet de tokens de diseno tiene que servirse desde /static -
sin esto ninguna pantalla reskineada carga sus colores/tipografia."""

import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import config


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(config, "_cache", {**config._DEFAULTS, "brain_webhook_url": ""})

    from fastapi.testclient import TestClient
    from db.models import init_db
    import web.api as api
    api.Session = init_db(str(config.DB_PATH))
    return TestClient(api.app, raise_server_exceptions=False)


def test_plainspoken_css_is_served(client):
    r = client.get("/static/css/plainspoken.css")
    assert r.status_code == 200
    assert "text/css" in r.headers["content-type"]


def test_plainspoken_css_imports_all_token_files(client):
    r = client.get("/static/css/plainspoken.css")
    body = r.text
    for token_file in ("fonts.css", "colors.css", "typography.css",
                       "spacing.css", "effects.css", "base.css"):
        assert token_file in body, f"plainspoken.css no importa tokens/{token_file}"


def test_colors_css_defines_the_core_tokens(client):
    r = client.get("/static/css/tokens/colors.css")
    assert r.status_code == 200
    for token in ("--paper:", "--accent:", "--ink-1:", "--rec:"):
        assert token in r.text


def test_static_files_no_permiten_cache_heuristica(client):
    """Regresion: StaticFiles manda Last-Modified pero no Cache-Control, y sin
    ese header el navegador (Chrome, pywebview) sirve el CSS/JS viejo del
    disco local sin ni siquiera preguntarle al servidor (cache heuristica de
    RFC 7234). Verificado en vivo el 2026-09-08: tras cambiar la paleta y
    reiniciar Plainspoken entero, la ventana seguia mostrando los colores viejos
    hasta un fetch con cache:'no-store'. Cache-Control: no-cache fuerza
    revalidacion por ETag en cada carga, asi un cambio de CSS/JS se ve
    apenas se reinicia Plainspoken (o incluso sin reiniciar)."""
    for path in ("/static/css/plainspoken.css", "/static/js/app.js"):
        r = client.get(path)
        assert r.status_code == 200
        assert r.headers.get("cache-control") == "no-cache", (
            f"{path} no manda Cache-Control: no-cache, "
            f"el navegador puede cachear la version vieja para siempre"
        )


def test_index_links_plainspoken_css_and_has_home_nav(client):
    r = client.get("/")
    assert r.status_code == 200
    body = r.text
    assert '/static/css/plainspoken.css' in body
    assert 'id="nav-home"' in body
    assert "Plainspoken" in body


def test_index_has_home_section_and_defaults_to_it(client):
    r = client.get("/")
    body = r.text
    assert 'id="section-home"' in body
    # Home is NOT hidden by default; every other section starts hidden.
    home_section_start = body.index('id="section-home"')
    home_tag_open = body.rfind("<section", 0, home_section_start)
    home_tag_line = body[home_tag_open:home_section_start + 20]
    assert "hidden" not in home_tag_line


def test_index_has_home_dom_ids_used_by_load_home(client):
    """loadHome() en app.js hace getElementById() sobre estos cinco ids y los
    desreferencia sin chequear null - si faltan del HTML, revienta."""
    r = client.get("/")
    body = r.text
    for dom_id in ("home-stat-words", "home-stat-minutes", "home-stat-streak",
                   "home-activity-list", "home-activity-empty"):
        assert f'id="{dom_id}"' in body, f"falta id={dom_id} en index.html"


def test_index_agrega_cache_buster_a_los_assets_estaticos(client):
    """Regresion: sin un ?v= atado al mtime real, un cliente con el CSS/JS
    viejo ya en su cache de disco (la ventana de escritorio de Plainspoken lleva
    meses abierta) sigue sirviendolo sin revalidar aunque el servidor ya
    mande Cache-Control: no-cache - ese header solo protege cache NUEVA."""
    r = client.get("/")
    body = r.text
    import re
    css_match = re.search(r'/static/css/plainspoken\.css\?v=(\d+)', body)
    js_match = re.search(r'/static/js/app\.js\?v=(\d+)', body)
    assert css_match, "index.html no versiona plainspoken.css"
    assert js_match, "index.html no versiona app.js"
    assert css_match.group(1) == js_match.group(1), "las dos versiones deberian salir del mismo mtime"


def test_meeting_window_agrega_cache_buster(client):
    r = client.get("/meeting-window")
    import re
    assert re.search(r'/static/css/plainspoken\.css\?v=\d+', r.text)
