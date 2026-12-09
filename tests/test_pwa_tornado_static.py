"""PWA con el servidor Tornado de Streamlit 1.53 (fix/pwa-static-serving).

Arranca Streamlit real en un puerto libre con una carpeta estatica TEMPORAL (copia minima de index.html y del
manifest interno de Streamlit) preparada igual que la imagen Docker: --patch-streamlit-index y
--install-streamlit-static. No escribe en site-packages: el subproceso redirige file_util.get_static_dir().
"""

from __future__ import annotations

import hashlib
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for _p in (ROOT, ROOT / "src", ROOT / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import pwa_server  # noqa: E402
import pwa_support  # noqa: E402

streamlit = pytest.importorskip("streamlit")
from streamlit import file_util  # noqa: E402

REAL_STATIC_DIR = Path(file_util.get_static_dir())

# Streamlit con su carpeta estatica redirigida; servidor Tornado explicito (por defecto en 1.53).
_LAUNCHER = """
import sys
from streamlit import file_util
_STATIC_DIR = sys.argv[1]
file_util.get_static_dir = lambda: _STATIC_DIR
from streamlit.web import cli
sys.argv = ["streamlit", "run", sys.argv[2], "--server.port", sys.argv[3], "--server.address", "127.0.0.1",
            "--server.headless", "true", "--server.useStarlette", "false", "--global.developmentMode", "false",
            "--browser.gatherUsageStats", "false"]
cli.main()
"""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _site_packages_fingerprint() -> str:
    digest = hashlib.sha256()
    for name in sorted(os.listdir(REAL_STATIC_DIR)):
        digest.update(name.encode())
        if (REAL_STATIC_DIR / name).is_file():
            digest.update((REAL_STATIC_DIR / name).read_bytes())
    return digest.hexdigest()


def _start_streamlit(tmp_path: Path, install_assets: bool):
    static_dir = tmp_path / "streamlit_static"
    static_dir.mkdir()
    for name in ("index.html", "manifest.json"):
        shutil.copyfile(REAL_STATIC_DIR / name, static_dir / name)
    pwa_support.patch_streamlit_index_html(static_dir / "index.html")
    if install_assets:
        pwa_server.install_pwa_static_assets(static_dir)
    app = tmp_path / "app_min.py"
    app.write_text("import streamlit as st\nst.write('ok')\n", encoding="utf-8")
    port = _free_port()
    log = open(tmp_path / "streamlit.log", "wb")
    proc = subprocess.Popen([sys.executable, "-c", _LAUNCHER, str(static_dir), str(app), str(port)],
                            stdout=log, stderr=subprocess.STDOUT, cwd=str(tmp_path))
    base_url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 90
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        try:
            with urllib.request.urlopen(base_url + "/_stcore/health", timeout=2) as resp:
                if resp.status == 200:
                    return proc, log, base_url, static_dir
        except OSError:
            time.sleep(0.5)
    proc.kill()
    log.close()
    pytest.fail("Streamlit no arranco: " + (tmp_path / "streamlit.log").read_text(errors="replace")[-2000:])


def _stop(proc, log) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
    log.close()


@pytest.fixture(scope="module")
def site_packages_before():
    return _site_packages_fingerprint()


def test_tornado_serves_pwa_assets_from_streamlit_static_dir(tmp_path: Path, site_packages_before: str):
    assert streamlit.__version__ == "1.53.0", "el pin de requirements es streamlit==1.53.0 (Tornado)"
    proc, log, base_url, static_dir = _start_streamlit(tmp_path, install_assets=True)
    try:
        assert pwa_server.verify_pwa_http(base_url) == []

        # Comprobaciones explicitas (las mismas que el verificador, legibles aqui).
        with urllib.request.urlopen(base_url + pwa_support.PWA_MANIFEST_PATH) as resp:
            assert resp.status == 200
            assert resp.headers["Content-Type"].split(";")[0] in {"application/json", "application/manifest+json"}
            manifest_body = resp.read().decode("utf-8")
        assert "../lib/src/" not in manifest_body and '"start_url": "/"' in manifest_body
        with urllib.request.urlopen(base_url + "/service-worker.js") as resp:
            assert resp.headers["Content-Type"].split(";")[0] in {"text/javascript", "application/javascript"}
            assert resp.read().decode("utf-8").startswith("/* IJF SOR 2026 Assistant")
        with urllib.request.urlopen(base_url + "/") as resp:
            assert f'<link rel="manifest" href="{pwa_support.PWA_MANIFEST_PATH}"' in resp.read().decode("utf-8")

        # El manifest interno de Streamlit sigue intacto y no se confunde con el de la PWA.
        assert (static_dir / "manifest.json").read_bytes() == (REAL_STATIC_DIR / "manifest.json").read_bytes()
    finally:
        _stop(proc, log)
    assert _site_packages_fingerprint() == site_packages_before, "el test no debe tocar site-packages"


def test_verifier_rejects_text_html_fallback_without_installed_assets(tmp_path: Path, site_packages_before: str):
    """Reproduce produccion antes del fix: <head> inyectado, activos sin copiar -> Tornado responde index.html."""
    proc, log, base_url, _static_dir = _start_streamlit(tmp_path, install_assets=False)
    try:
        failures = pwa_server.verify_pwa_http(base_url)
    finally:
        _stop(proc, log)
    for route in pwa_support.PWA_ASSETS:
        assert f"{route}: text/html (fallback a index.html de Streamlit)" in failures
    assert _site_packages_fingerprint() == site_packages_before


def test_install_pwa_static_assets_is_idempotent_and_never_overwrites_streamlit_files(tmp_path: Path, monkeypatch):
    first = pwa_server.install_pwa_static_assets(tmp_path)
    second = pwa_server.install_pwa_static_assets(tmp_path)
    assert first == second and sorted(p.name for p in tmp_path.iterdir()) == sorted(
        route.lstrip("/") for route in pwa_support.PWA_ASSETS)
    clash = dict(pwa_support.PWA_ASSETS)
    clash["/manifest.json"] = clash.pop(pwa_support.PWA_MANIFEST_PATH)
    monkeypatch.setattr(pwa_server, "PWA_ASSETS", clash)
    with pytest.raises(RuntimeError, match="pertenece a Streamlit"):
        pwa_server.install_pwa_static_assets(tmp_path)


def test_smoke_test_deploy_runs_pwa_http_verification():
    smoke = (ROOT / "scripts" / "smoke_test_deploy.sh").read_text(encoding="utf-8")
    assert "scripts/pwa_server.py --verify-http" in smoke
    assert "localhost:8501" in smoke
