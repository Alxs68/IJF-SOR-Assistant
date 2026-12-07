"""Aislamiento de las pruebas automatizadas: ninguna prueba puede llamar a un proveedor real (Gemini, Groq).

1. Antes de importar cualquier modulo de prueba, las claves de los proveedores se fijan VACIAS en el entorno del
   proceso de pytest. Vacias y no eliminadas: src/llm_provider.py rellena desde el .env las variables que NO existen,
   y asi no puede volver a cargar las claves reales. No se toca el .env ni las variables persistentes de Windows.
2. urllib.request.urlopen queda protegido: una peticion a un host de proveedor lanza RealProviderCallBlocked.
   Las pruebas que simulan la red con patch/mock siguen funcionando (sustituyen temporalmente esta proteccion).
3. Las pruebas marcadas @pytest.mark.live se omiten salvo con --run-live. Solo con --run-live se conservan las claves
   del entorno y se quita la proteccion de red; sin esa opcion la suite es 100 % offline.
4. Flags de produccion neutros: la suite prueba los valores por defecto del codigo, sea cual sea el .env local.
   - IJF_PRODUCTION_FLAGS=0: importar app.py no aplica al proceso los flags de docker-compose.yml.
   - Cada flag booleano de docker-compose.yml ("0"/"1") se fija VACIO: llm_provider no lo rellena desde el .env, y
     vacio equivale a ausente tanto en los flags "== '1'" (apagado) como en los "!= '0'" (encendido). Cada prueba
     fija con monkeypatch los que necesita.
"""
import os
import sys
import urllib.request

import pytest

RUN_LIVE = "--run-live" in sys.argv

PROVIDER_KEYS = ("GEMINI_API_KEY", "GEMINI_API_KEY_FREE", "GEMINI_API_KEY_PAID", "GOOGLE_API_KEY", "GROQ_API_KEY")
PROVIDER_HOSTS = ("generativelanguage.googleapis.com", "api.groq.com")

if not RUN_LIVE:
    for _k in PROVIDER_KEYS:
        os.environ[_k] = ""
os.environ["IJF_PRODUCTION_FLAGS"] = "0"
try:
    import re as _re
    with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docker-compose.yml"),
              encoding="utf-8") as _fh:
        for _k, _v in _re.findall(r'(?m)^\s+([A-Z][A-Z0-9_]+):\s*"([01])"', _fh.read()):
            os.environ[_k] = ""
except OSError:
    pass


class RealProviderCallBlocked(RuntimeError):
    """Una prueba intento conectarse a un proveedor real."""


_real_urlopen = urllib.request.urlopen


def _guarded_urlopen(req, *args, **kwargs):
    url = getattr(req, "full_url", None) or str(req)
    if any(h in url for h in PROVIDER_HOSTS):
        raise RealProviderCallBlocked("llamada real a proveedor bloqueada en pruebas: " + url.split("?")[0])
    return _real_urlopen(req, *args, **kwargs)


if not RUN_LIVE:
    urllib.request.urlopen = _guarded_urlopen
urllib.request._ijf_guarded_urlopen = _guarded_urlopen


def pytest_addoption(parser):
    parser.addoption("--run-live", action="store_true", default=False,
                     help="ejecuta las pruebas @pytest.mark.live contra proveedores reales (consume cuota)")


def pytest_configure(config):
    config.addinivalue_line("markers", "live: prueba contra un proveedor real; solo con --run-live")


def pytest_collection_modifyitems(config, items):
    if config.getoption("--run-live"):
        return
    skip = pytest.mark.skip(reason="prueba en vivo: usar --run-live")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)
