"""Mision 11: pruebas unitarias y de integracion HTTP para el soporte PWA."""

from __future__ import annotations

import json
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for _p in (ROOT, ROOT / "src", ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import generate_pwa_icons  # noqa: E402
import pwa_server  # noqa: E402
import pwa_support  # noqa: E402

PWA_DIR = ROOT / "static" / "pwa"


def _read_png_dimensions(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", f"{path} no tiene firma PNG valida"
    chunk_len, chunk_type = struct.unpack(">I4s", data[8:16])
    assert chunk_type == b"IHDR" and chunk_len == 13
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def test_pwa_manifest_exists_and_is_valid():
    manifest_path = PWA_DIR / "ijf-pwa-manifest.json"
    assert manifest_path.is_file(), "Falta static/pwa/ijf-pwa-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert manifest["name"] == "IJF SOR 2026 Assistant"
    assert manifest["short_name"] == "IJF SOR"
    assert manifest["start_url"] == "/"
    assert manifest["scope"] == "/"
    assert manifest["display"] == "standalone"
    assert manifest["background_color"] == "#0B1F3A"
    assert manifest["theme_color"] == "#0B1F3A"

    icons = manifest["icons"]
    assert len(icons) == 4
    icon_tuples = {(i["src"], i["sizes"], i["type"], i["purpose"]) for i in icons}
    assert icon_tuples == {
        ("/icon-192.png", "192x192", "image/png", "any"),
        ("/icon-512.png", "512x512", "image/png", "any"),
        ("/icon-192.png", "192x192", "image/png", "maskable"),
        ("/icon-512.png", "512x512", "image/png", "maskable"),
    }
    assert all(i["purpose"] in {"any", "maskable"} for i in icons)


def test_service_worker_exists_and_protects_streamlit_websockets():
    sw_path = PWA_DIR / "service-worker.js"
    assert sw_path.is_file(), "Falta static/pwa/service-worker.js"
    sw = sw_path.read_text(encoding="utf-8")

    assert 'ijf-sor-pwa-v3' in sw  # v3: precache con /ijf-pwa-manifest.json
    assert 'addEventListener("install"' in sw or "addEventListener('install'" in sw
    assert "skipWaiting" in sw
    assert 'addEventListener("activate"' in sw or "addEventListener('activate'" in sw
    assert "clients.claim" in sw
    assert 'addEventListener("fetch"' in sw or "addEventListener('fetch'" in sw
    assert "/_stcore/" in sw
    assert "websocket" in sw.lower()
    assert "fetch(request)" in sw


@pytest.mark.parametrize(
    ("filename", "expected_size"),
    [
        ("icon-192.png", (192, 192)),
        ("icon-512.png", (512, 512)),
        ("apple-touch-icon.png", (180, 180)),
    ],
)
def test_pwa_icons_exist_with_exact_dimensions(filename: str, expected_size: tuple[int, int]):
    icon_path = PWA_DIR / filename
    assert icon_path.is_file(), f"Falta static/pwa/{filename}"
    assert icon_path.stat().st_size > 1000
    assert _read_png_dimensions(icon_path) == expected_size


def test_generate_pwa_icons_script_is_reproducible(tmp_path: Path):
    generated = generate_pwa_icons.generate_icons(
        out_dir=tmp_path,
        specs=(("icon-192.png", 192), ("apple-touch-icon.png", 180)),
    )
    assert len(generated) == 2
    assert _read_png_dimensions(tmp_path / "icon-192.png") == (192, 192)
    assert _read_png_dimensions(tmp_path / "apple-touch-icon.png") == (180, 180)
    # Reproducibilidad exacta byte a byte contra los iconos versionados
    assert (tmp_path / "icon-192.png").read_bytes() == (PWA_DIR / "icon-192.png").read_bytes()


def test_inject_pwa_head_is_complete_and_idempotent(tmp_path: Path):
    sample_html = "<!DOCTYPE html><html><head><title>Streamlit</title></head><body><div id='root'></div></body></html>"
    injected = pwa_support.inject_pwa_head(sample_html)

    assert '<link rel="manifest" href="/ijf-pwa-manifest.json"' in injected
    assert '<meta name="theme-color" content="#0B1F3A"' in injected
    assert '<meta name="apple-mobile-web-app-capable" content="yes"' in injected
    assert '<link rel="apple-touch-icon"' in injected and 'href="/apple-touch-icon.png"' in injected
    assert '.register("/service-worker.js"' in injected
    assert "beforeinstallprompt" in injected
    assert injected.index(pwa_support.PWA_HEAD_MARKER) < injected.index("</head>")

    # Idempotencia: aplicar dos veces no duplica el bloque
    assert pwa_support.inject_pwa_head(injected) == injected

    # Parcheo de archivo en disco
    fake_index = tmp_path / "index.html"
    fake_index.write_text(sample_html, encoding="utf-8")
    pwa_support.patch_streamlit_index_html(fake_index)
    once = fake_index.read_text(encoding="utf-8")
    pwa_support.patch_streamlit_index_html(fake_index)
    assert fake_index.read_text(encoding="utf-8") == once
    assert once.count(pwa_support.PWA_HEAD_MARKER) == 1


def test_starlette_pwa_routes_serve_root_assets_with_correct_content_types(tmp_path: Path):
    starlette_apps = pytest.importorskip("starlette.applications")
    testclient = pytest.importorskip("starlette.testclient")

    fake_index = tmp_path / "index.html"
    fake_index.write_text("<!DOCTYPE html><html><head><title>Test</title></head><body></body></html>", encoding="utf-8")

    routes = pwa_server.create_pwa_starlette_routes(pwa_dir=PWA_DIR, index_path=fake_index)
    app = starlette_apps.Starlette(routes=routes)
    client = testclient.TestClient(app)

    r_manifest = client.get("/ijf-pwa-manifest.json")
    assert r_manifest.status_code == 200
    assert r_manifest.headers["content-type"].startswith("application/manifest+json")
    assert r_manifest.headers.get("cache-control") == "no-cache"
    assert r_manifest.json()["short_name"] == "IJF SOR"

    r_sw = client.get("/service-worker.js")
    assert r_sw.status_code == 200
    assert r_sw.headers["content-type"].startswith("application/javascript")
    assert r_sw.headers.get("cache-control") == "no-cache"
    assert r_sw.headers.get("service-worker-allowed") == "/"
    assert "skipWaiting" in r_sw.text

    for icon_url in ("/icon-192.png", "/icon-512.png", "/apple-touch-icon.png"):
        r_icon = client.get(icon_url)
        assert r_icon.status_code == 200
        assert r_icon.headers["content-type"].startswith("image/png")
        assert r_icon.content[:8] == b"\x89PNG\r\n\x1a\n"

    r_root = client.get("/")
    assert r_root.status_code == 200
    assert r_root.headers["content-type"].startswith("text/html")
    assert '<link rel="manifest" href="/ijf-pwa-manifest.json"' in r_root.text
    assert 'href="/apple-touch-icon.png"' in r_root.text
    assert '.register("/service-worker.js"' in r_root.text


def test_asgi_middleware_serves_pwa_assets_and_passes_through_streamlit_routes(tmp_path: Path):
    starlette_apps = pytest.importorskip("starlette.applications")
    starlette_responses = pytest.importorskip("starlette.responses")
    starlette_routing = pytest.importorskip("starlette.routing")
    testclient = pytest.importorskip("starlette.testclient")

    async def _health(request):
        return starlette_responses.PlainTextResponse("ok")

    inner_app = starlette_apps.Starlette(
        routes=[starlette_routing.Route("/_stcore/health", _health)]
    )
    fake_index = tmp_path / "index.html"
    fake_index.write_text(
        "<!DOCTYPE html><html><head><title>Inner</title></head><body></body></html>",
        encoding="utf-8",
    )

    wrapped = pwa_server.PwaAsgiMiddleware(inner_app, pwa_dir=PWA_DIR, index_path=fake_index)
    client = testclient.TestClient(wrapped)

    # Rutas PWA en la raiz
    r_manifest = client.get("/ijf-pwa-manifest.json")
    assert r_manifest.status_code == 200
    assert r_manifest.headers["content-type"].startswith("application/manifest+json")
    assert r_manifest.json()["short_name"] == "IJF SOR"

    r_sw = client.get("/service-worker.js")
    assert r_sw.status_code == 200
    assert r_sw.headers["content-type"].startswith("application/javascript")
    assert r_sw.headers.get("service-worker-allowed") == "/"

    for icon_url in ("/icon-192.png", "/icon-512.png", "/apple-touch-icon.png"):
        r_icon = client.get(icon_url)
        assert r_icon.status_code == 200
        assert r_icon.headers["content-type"].startswith("image/png")
        assert r_icon.content[:8] == b"\x89PNG\r\n\x1a\n"

    # HEAD tambien soportado
    r_head = client.head("/ijf-pwa-manifest.json")
    assert r_head.status_code == 200
    assert r_head.content == b""

    # Inyeccion <head> en / y /index.html
    for html_url in ("/", "/index.html"):
        r_html = client.get(html_url)
        assert r_html.status_code == 200
        assert r_html.headers["content-type"].startswith("text/html")
        assert '<link rel="manifest" href="/ijf-pwa-manifest.json"' in r_html.text
        assert '.register("/service-worker.js"' in r_html.text

    # Las rutas internas de Streamlit pasan sin interferencia
    r_health = client.get("/_stcore/health")
    assert r_health.status_code == 200
    assert r_health.text == "ok"


def test_install_pwa_server_hooks_real_streamlit_without_private_tornado_attrs(monkeypatch):
    """Verifica que install_pwa_server_hooks() funciona contra streamlit.web.server real sin AttributeError."""
    uvicorn = pytest.importorskip("uvicorn")
    starlette_apps = pytest.importorskip("starlette.applications")
    testclient = pytest.importorskip("starlette.testclient")
    import streamlit.web.server.server as st_server  # noqa: F401
    from streamlit.web.server.starlette import starlette_app

    # Guardar originales para restaurar al finalizar el test
    monkeypatch.setattr(pwa_server, "_HOOKS_INSTALLED", False)
    monkeypatch.setattr(uvicorn.Config, "load", uvicorn.Config.load)
    if hasattr(starlette_app, "create_starlette_app"):
        monkeypatch.setattr(starlette_app, "create_starlette_app", starlette_app.create_starlette_app)

    # Simular Streamlit >= 1.54 donde Server ya no tiene _create_app
    if hasattr(st_server.Server, "_create_app"):
        monkeypatch.delattr(st_server.Server, "_create_app")

    # No debe lanzar AttributeError ni ninguna excepcion
    pwa_server.install_pwa_server_hooks(pwa_dir=PWA_DIR)
    # Llamada idempotente
    pwa_server.install_pwa_server_hooks(pwa_dir=PWA_DIR)

    # Comprobar que uvicorn.Config.load() envuelve la app ASGI con PwaAsgiMiddleware
    dummy_app = starlette_apps.Starlette()
    cfg = uvicorn.Config(dummy_app)
    cfg.load()
    assert isinstance(cfg.loaded_app, pwa_server.PwaAsgiMiddleware)

    client = testclient.TestClient(cfg.loaded_app)
    r = client.get("/ijf-pwa-manifest.json")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/manifest+json")


def test_install_button_and_app_integration():
    btn_es = pwa_support.get_install_button_html("es")
    assert "📲 Instalar App" in btn_es
    assert 'id="ijf-pwa-install-btn"' in btn_es

    js_es = pwa_support.get_install_controller_js("es")
    assert "window.parent" in js_es
    assert "beforeinstallprompt" in js_es
    assert "display-mode: standalone" in js_es
    assert "Agregar a pantalla de inicio" in js_es
    assert "Toca Compartir" in js_es

    app_src = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "import pwa_support as _pwa" in app_src
    assert "_pwa.get_install_button_html(" in app_src
    assert "_pwa.get_install_controller_js(" in app_src


def test_dockerfile_copies_static_and_uses_pwa_launcher():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    # M15: static/ viaja con COPY . . (sin COPY duplicado); no debe estar excluido en .dockerignore
    assert "COPY --chown=appuser:appuser . ." in dockerfile
    ignored = [l.strip() for l in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()]
    assert not any(l.startswith("static") for l in ignored)
    assert "scripts/pwa_server.py" in dockerfile
    assert "--patch-streamlit-index --install-streamlit-static" in dockerfile
    # La copia a site-packages ocurre como root, antes de bajar privilegios.
    assert dockerfile.index("--install-streamlit-static") < dockerfile.index("\nUSER appuser")
