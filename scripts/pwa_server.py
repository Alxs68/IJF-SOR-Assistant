#!/usr/bin/env python3
"""Lanzador PWA para Streamlit (Starlette / Uvicorn ASGI).

Envuelve la aplicacion ASGI de Streamlit mediante un middleware ASGI 3 puro
(PwaAsgiMiddleware) que:
  - Sirve /ijf-pwa-manifest.json, /service-worker.js, /icon-192.png, /icon-512.png y
    /apple-touch-icon.png directamente desde la raiz con su Content-Type oficial
    y cabeceras de cache adecuadas.
  - Inyecta las etiquetas <head> PWA y el registro del Service Worker en / y
    /index.html.
  - Deja pasar intactos los WebSockets (/_stcore/stream), lifespan, /_stcore/*,
    /media/*, /static/* y cualquier peticion no GET/HEAD.

No depende de atributos privados obsoletos de Tornado (como Server._create_app),
por lo que es plenamente compatible con Streamlit >= 1.53 (Starlette + Uvicorn).

Con el servidor Tornado (Streamlit 1.53, server.useStarlette=false por defecto) el middleware no interviene: la
imagen Docker copia los activos PWA a la carpeta estatica de Streamlit (--install-streamlit-static), que Tornado
sirve en la raiz con el Content-Type de su extension. El middleware se conserva para el servidor Starlette.

Uso:
  - En produccion / Docker:
      python scripts/pwa_server.py app.py --server.address=0.0.0.0 --server.port=8501
  - Build de la imagen Docker (como root: escribe en site-packages):
      python scripts/pwa_server.py --patch-streamlit-index --install-streamlit-static
  - Verificacion HTTP contra un servidor en marcha (smoke-test):
      python scripts/pwa_server.py --verify-http http://localhost:8501
"""

from __future__ import annotations

import json
import shutil
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Sequence

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.pwa_support import (  # noqa: E402
    PWA_ASSETS,
    PWA_MANIFEST_PATH,
    PWA_STATIC_DIR,
    inject_pwa_head,
    patch_streamlit_index_html,
    resolve_streamlit_index_path,
)

_HOOKS_INSTALLED = False


# Archivos propios de la carpeta estatica de Streamlit que la copia PWA nunca debe pisar.
_STREAMLIT_OWNED_STATIC_FILES = frozenset({"index.html", "manifest.json", "favicon.png"})


def install_pwa_static_assets(static_dir: Path | str | None = None, pwa_dir: Path = PWA_STATIC_DIR) -> List[Path]:
    """Copia los activos PWA (manifest, service worker, iconos) a la carpeta estatica de Streamlit, que su servidor
    (Tornado o Starlette) sirve en la raiz. Sin hooks: solo coloca archivos, como patch_streamlit_index_html.
    Idempotente. Nunca sobrescribe un archivo propio de Streamlit (p. ej. su manifest.json interno)."""
    if static_dir is None:
        from streamlit import file_util

        static_dir = file_util.get_static_dir()
    target_dir = Path(static_dir)
    copied: List[Path] = []
    for route_path, (filename, _content_type, _headers) in PWA_ASSETS.items():
        target = target_dir / route_path.lstrip("/")
        source = Path(pwa_dir) / filename
        if target.name in _STREAMLIT_OWNED_STATIC_FILES:
            raise RuntimeError(f"{target} pertenece a Streamlit: el activo PWA necesita otro nombre")
        shutil.copyfile(source, target)
        copied.append(target)
    return copied


# Content-Type aceptados por extension: el servidor Tornado los deriva de mimetypes (application/json,
# text/javascript); el middleware ASGI usa los de PWA_ASSETS. text/html (fallback a index.html) siempre es fallo.
_ACCEPTED_CONTENT_TYPES = {
    ".json": {"application/json", "application/manifest+json"},
    ".js": {"text/javascript", "application/javascript"},
    ".png": {"image/png"},
}


def _http_get(url: str, timeout: float) -> tuple[int, str, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 (URL local del servidor propio)
            return resp.status, resp.headers.get("Content-Type", ""), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Content-Type", ""), b""


def verify_pwa_http(base_url: str, timeout: float = 10.0, pwa_dir: Path = PWA_STATIC_DIR) -> List[str]:
    """Comprueba por HTTP que un servidor en marcha expone la PWA. Devuelve la lista de fallos (vacia = correcto).
    La usan el test contra Streamlit real y scripts/smoke_test_deploy.sh (--verify-http)."""
    base = base_url.rstrip("/")
    failures: List[str] = []

    def check_asset(path: str) -> bytes | None:
        try:
            status, content_type, body = _http_get(base + path, timeout)
        except (urllib.error.URLError, OSError) as exc:
            failures.append(f"{path}: sin respuesta ({type(exc).__name__})")
            return None
        mime = content_type.split(";")[0].strip().lower()
        accepted = _ACCEPTED_CONTENT_TYPES[Path(path).suffix]
        if status != 200:
            failures.append(f"{path}: HTTP {status}")
        elif mime == "text/html":
            failures.append(f"{path}: text/html (fallback a index.html de Streamlit)")
        elif mime not in accepted:
            failures.append(f"{path}: Content-Type {mime or '(vacio)'} no esta en {sorted(accepted)}")
        else:
            return body
        return None

    bodies = {route: check_asset(route) for route in PWA_ASSETS}

    manifest_body = bodies.get(PWA_MANIFEST_PATH)
    if manifest_body is not None:
        try:
            manifest = json.loads(manifest_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            failures.append(f"{PWA_MANIFEST_PATH}: no es JSON valido")
        else:
            expected = json.loads((Path(pwa_dir) / PWA_ASSETS[PWA_MANIFEST_PATH][0]).read_text(encoding="utf-8"))
            if not isinstance(manifest, dict) or any(str(k).startswith("../lib/src/") for k in manifest):
                failures.append(f"{PWA_MANIFEST_PATH}: es el manifest interno de Streamlit, no el de la PWA")
            elif manifest != expected:
                failures.append(f"{PWA_MANIFEST_PATH}: no coincide con static/pwa")
            else:
                if manifest.get("start_url") != "/" or manifest.get("scope") != "/" or not manifest.get("icons"):
                    failures.append(f"{PWA_MANIFEST_PATH}: start_url/scope distintos de '/' o sin icons")
                for src in sorted({icon.get("src", "") for icon in manifest.get("icons", [])}):
                    if not src.startswith("/") or Path(src).suffix != ".png":
                        failures.append(f"{PWA_MANIFEST_PATH}: icons[].src no valido: {src!r}")
                    else:
                        check_asset(src)

    sw_body = bodies.get("/service-worker.js")
    if sw_body is not None:
        sw_text = sw_body.decode("utf-8", errors="replace").lstrip()
        if sw_text.startswith("<") or "CACHE_NAME" not in sw_text or "addEventListener" not in sw_text:
            failures.append("/service-worker.js: el cuerpo no es el service worker de la PWA")

    try:
        status, _content_type, body = _http_get(base + "/", timeout)
    except (urllib.error.URLError, OSError) as exc:
        failures.append(f"/: sin respuesta ({type(exc).__name__})")
    else:
        root_html = body.decode("utf-8", errors="replace")
        if status != 200:
            failures.append(f"/: HTTP {status}")
        if f'<link rel="manifest" href="{PWA_MANIFEST_PATH}"' not in root_html:
            failures.append("/: falta <link rel=\"manifest\"> de la PWA en <head>")
        if 'register("/service-worker.js"' not in root_html:
            failures.append("/: falta el registro del service worker")
    return failures


def _normalize_prefix(base_url: str | None) -> str:
    cleaned = (base_url or "").strip("/")
    return f"/{cleaned}" if cleaned else ""


def _read_injected_index(index_path: Path | None = None) -> str:
    target = index_path if index_path is not None else resolve_streamlit_index_path()
    return inject_pwa_head(target.read_text(encoding="utf-8"))


async def _send_asgi_response(
    send: Any,
    status: int,
    body: bytes,
    content_type: str,
    extra_headers: Mapping[str, str],
    method: str,
) -> None:
    headers: list[tuple[bytes, bytes]] = [
        (b"content-type", content_type.encode("latin-1")),
        (b"content-length", str(len(body)).encode("latin-1")),
    ]
    for key, val in extra_headers.items():
        headers.append((key.lower().encode("latin-1"), val.encode("latin-1")))

    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": b"" if method == "HEAD" else body})


class PwaAsgiMiddleware:
    """Middleware ASGI 3 puro que sirve los activos PWA en raiz e inyecta <head>."""

    def __init__(
        self,
        app: Any,
        pwa_dir: Path = PWA_STATIC_DIR,
        index_path: Path | None = None,
        base_url: str | None = None,
    ) -> None:
        self.app = app
        self.pwa_dir = Path(pwa_dir)
        self.index_path = Path(index_path) if index_path is not None else None
        self.prefix = _normalize_prefix(base_url)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        # Dejar pasar sin tocar WebSockets (/_stcore/stream), lifespan y otros protocolos
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        method = (scope.get("method") or "GET").upper()
        if method not in ("GET", "HEAD"):
            await self.app(scope, receive, send)
            return

        path = scope.get("path") or "/"
        rel_path = path
        if self.prefix:
            if path == self.prefix:
                rel_path = "/"
            elif path.startswith(self.prefix + "/"):
                rel_path = path[len(self.prefix) :]
            else:
                await self.app(scope, receive, send)
                return

        if rel_path in PWA_ASSETS:
            filename, content_type, extra_headers = PWA_ASSETS[rel_path]
            file_path = self.pwa_dir / filename
            if not file_path.is_file():
                await _send_asgi_response(
                    send, 404, b"Not Found", "text/plain; charset=utf-8", {}, method
                )
                return
            await _send_asgi_response(
                send, 200, file_path.read_bytes(), content_type, extra_headers, method
            )
            return

        if rel_path in ("/", "/index.html"):
            html_bytes = _read_injected_index(index_path=self.index_path).encode("utf-8")
            await _send_asgi_response(
                send,
                200,
                html_bytes,
                "text/html; charset=utf-8",
                {"Cache-Control": "no-cache"},
                method,
            )
            return

        await self.app(scope, receive, send)


def create_pwa_starlette_routes(
    pwa_dir: Path = PWA_STATIC_DIR,
    index_path: Path | None = None,
    base_url: str | None = None,
) -> List[Any]:
    """Crea rutas Starlette equivalentes para activos PWA en la raiz y el HTML principal."""
    from starlette.responses import HTMLResponse, Response
    from starlette.routing import Route

    prefix = _normalize_prefix(base_url)
    routes: List[Any] = []

    def _make_asset_endpoint(
        file_path: Path, media_type: str, extra_headers: Dict[str, str]
    ) -> Callable[..., Any]:
        async def _serve_asset(request: Any) -> Response:
            if not file_path.is_file():
                return Response(content="Not Found", status_code=404, media_type="text/plain")
            return Response(
                content=file_path.read_bytes(),
                status_code=200,
                media_type=media_type,
                headers=dict(extra_headers),
            )

        return _serve_asset

    for route_path, (filename, content_type, extra_headers) in PWA_ASSETS.items():
        endpoint = _make_asset_endpoint(pwa_dir / filename, content_type, extra_headers)
        routes.append(Route(f"{prefix}{route_path}", endpoint, methods=["GET", "HEAD"]))

    async def _serve_index(request: Any) -> Response:
        return HTMLResponse(
            content=_read_injected_index(index_path=index_path),
            status_code=200,
            headers={"Cache-Control": "no-cache"},
        )

    root_path = f"{prefix}/" if prefix else "/"
    routes.append(Route(root_path, _serve_index, methods=["GET", "HEAD"]))
    routes.append(Route(f"{prefix}/index.html", _serve_index, methods=["GET", "HEAD"]))
    return routes


def _get_base_url_safe() -> str | None:
    try:
        from streamlit import config

        return config.get_option("server.baseUrlPath")
    except Exception:
        return None


def install_pwa_server_hooks(pwa_dir: Path = PWA_STATIC_DIR) -> None:
    """Instala envoltorios ASGI idempotentes sobre Starlette y Uvicorn (sin tocar Tornado)."""
    global _HOOKS_INSTALLED
    if _HOOKS_INSTALLED:
        return

    # 1. Envoltorio sobre uvicorn.Config.load (API publica de Uvicorn; cubre cualquier version ASGI de Streamlit)
    try:
        import uvicorn

        orig_load = uvicorn.Config.load

        def _load_with_pwa(self: Any) -> None:
            orig_load(self)
            loaded = getattr(self, "loaded_app", None)
            if loaded is not None and not isinstance(loaded, PwaAsgiMiddleware):
                self.loaded_app = PwaAsgiMiddleware(
                    loaded,
                    pwa_dir=pwa_dir,
                    base_url=_get_base_url_safe(),
                )

        uvicorn.Config.load = _load_with_pwa  # type: ignore[method-assign]
    except ImportError:
        pass

    # 2. Envoltorio adicional sobre create_starlette_app (cuando el modulo Starlette de Streamlit existe)
    try:
        from streamlit.web.server.starlette import starlette_app

        orig_create_app = getattr(starlette_app, "create_starlette_app", None)
        if callable(orig_create_app):

            def _create_starlette_app_with_pwa(runtime: Any) -> Any:
                app = orig_create_app(runtime)
                if not isinstance(app, PwaAsgiMiddleware):
                    return PwaAsgiMiddleware(
                        app,
                        pwa_dir=pwa_dir,
                        base_url=_get_base_url_safe(),
                    )
                return app

            starlette_app.create_starlette_app = _create_starlette_app_with_pwa  # type: ignore[assignment]
    except ImportError:
        pass

    _HOOKS_INSTALLED = True


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)

    if "--verify-http" in args:
        idx = args.index("--verify-http")
        base_url = args[idx + 1] if idx + 1 < len(args) else "http://localhost:8501"
        failures = verify_pwa_http(base_url)
        for failure in failures:
            print(f"FALLO PWA: {failure}")
        if not failures:
            print(f"PWA verificada en {base_url}: manifest, service worker, iconos y <head>")
        return 1 if failures else 0

    build_flags = {"--patch-streamlit-index", "--install-streamlit-static"}
    if build_flags & set(args):
        if "--patch-streamlit-index" in args:
            patched = patch_streamlit_index_html()
            print(f"Patched Streamlit index.html with PWA <head>: {patched}")
        if "--install-streamlit-static" in args:
            for path in install_pwa_static_assets():
                print(f"Installed PWA asset: {path}")
        return 0

    install_pwa_server_hooks()

    if not args:
        args = ["app.py", "--server.address=0.0.0.0", "--server.port=8501"]

    from streamlit.web import cli as stcli

    sys.argv = ["streamlit", "run", *args]
    stcli.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
