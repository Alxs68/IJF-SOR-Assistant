#!/usr/bin/env python3
"""Lanzador PWA para Streamlit (compatible con Starlette/Uvicorn y Tornado).

Sirve los archivos PWA directamente desde la raiz del servidor con su
Content-Type oficial y cabeceras de cache adecuadas, e inyecta las etiquetas
<head> PWA (manifest, theme-color, apple-touch-icon y registro del Service Worker)
en el documento HTML principal servido por Streamlit.

Uso:
  - En produccion / Docker:
      python scripts/pwa_server.py app.py --server.address=0.0.0.0 --server.port=8501
  - Parcheo idempotente de respaldo en build de imagen Docker:
      python scripts/pwa_server.py --patch-streamlit-index
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Callable, List, Sequence

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.pwa_support import (  # noqa: E402
    PWA_ASSETS,
    PWA_STATIC_DIR,
    inject_pwa_head,
    patch_streamlit_index_html,
    resolve_streamlit_index_path,
)

_HOOKS_INSTALLED = False


def _normalize_prefix(base_url: str | None) -> str:
    cleaned = (base_url or "").strip("/")
    return f"/{cleaned}" if cleaned else ""


def _read_injected_index(index_path: Path | None = None) -> str:
    target = index_path if index_path is not None else resolve_streamlit_index_path()
    return inject_pwa_head(target.read_text(encoding="utf-8"))


def create_pwa_starlette_routes(
    pwa_dir: Path = PWA_STATIC_DIR,
    index_path: Path | None = None,
    base_url: str | None = None,
) -> List[Any]:
    """Crea rutas Starlette para activos PWA en la raiz y el HTML principal."""
    from starlette.responses import HTMLResponse, Response
    from starlette.routing import Route

    prefix = _normalize_prefix(base_url)
    routes: List[Any] = []

    def _make_asset_endpoint(file_path: Path, media_type: str, extra_headers: dict[str, str]) -> Callable[..., Any]:
        async def _serve_asset(request: Any) -> Response:
            if not file_path.is_file():
                return Response(content="Not Found", status_code=404, media_type="text/plain")
            data = file_path.read_bytes()
            headers = dict(extra_headers)
            return Response(content=data, status_code=200, media_type=media_type, headers=headers)

        return _serve_asset

    for route_path, (filename, content_type, extra_headers) in PWA_ASSETS.items():
        endpoint = _make_asset_endpoint(pwa_dir / filename, content_type, extra_headers)
        routes.append(Route(f"{prefix}{route_path}", endpoint, methods=["GET", "HEAD"]))

    async def _serve_index(request: Any) -> Response:
        html_content = _read_injected_index(index_path=index_path)
        return HTMLResponse(
            content=html_content,
            status_code=200,
            headers={"Cache-Control": "no-cache"},
        )

    root_path = f"{prefix}/" if prefix else "/"
    routes.append(Route(root_path, _serve_index, methods=["GET", "HEAD"]))
    routes.append(Route(f"{prefix}/index.html", _serve_index, methods=["GET", "HEAD"]))
    return routes


def create_pwa_tornado_routes(
    pwa_dir: Path = PWA_STATIC_DIR,
    index_path: Path | None = None,
    base_url: str | None = None,
) -> List[Any]:
    """Crea rutas Tornado equivalentes para versiones anteriores de Streamlit."""
    import tornado.web

    prefix = _normalize_prefix(base_url)
    routes: List[Any] = []

    class _PwaAssetHandler(tornado.web.RequestHandler):
        def initialize(self, file_path: Path, content_type: str, extra_headers: dict[str, str]) -> None:
            self._file_path = file_path
            self._content_type = content_type
            self._extra_headers = extra_headers

        def _send(self, include_body: bool) -> None:
            if not self._file_path.is_file():
                self.set_status(404)
                if include_body:
                    self.write("Not Found")
                return
            self.set_header("Content-Type", self._content_type)
            for k, v in self._extra_headers.items():
                self.set_header(k, v)
            if include_body:
                self.write(self._file_path.read_bytes())

        def get(self) -> None:
            self._send(include_body=True)

        def head(self) -> None:
            self._send(include_body=False)

    class _PwaIndexHandler(tornado.web.RequestHandler):
        def initialize(self, idx_path: Path | None) -> None:
            self._idx_path = idx_path

        def _send(self, include_body: bool) -> None:
            self.set_header("Content-Type", "text/html; charset=utf-8")
            self.set_header("Cache-Control", "no-cache")
            if include_body:
                self.write(_read_injected_index(index_path=self._idx_path))

        def get(self) -> None:
            self._send(include_body=True)

        def head(self) -> None:
            self._send(include_body=False)

    for route_path, (filename, content_type, extra_headers) in PWA_ASSETS.items():
        routes.append(
            (
                rf"^{prefix}{route_path}$",
                _PwaAssetHandler,
                {
                    "file_path": pwa_dir / filename,
                    "content_type": content_type,
                    "extra_headers": dict(extra_headers),
                },
            )
        )

    root_regex = rf"^{prefix}/?$" if prefix else r"^/$"
    routes.append((root_regex, _PwaIndexHandler, {"idx_path": index_path}))
    routes.append((rf"^{prefix}/index\.html$", _PwaIndexHandler, {"idx_path": index_path}))
    return routes


def install_pwa_server_hooks(pwa_dir: Path = PWA_STATIC_DIR) -> None:
    """Engancha las rutas PWA en Starlette (Streamlit >= 1.53) y Tornado (fallback)."""
    global _HOOKS_INSTALLED
    if _HOOKS_INSTALLED:
        return

    from streamlit import config

    # 1. Hook Starlette / Uvicorn (Streamlit >= 1.53)
    try:
        from streamlit.web.server.starlette import starlette_app

        orig_create_routes = starlette_app.create_streamlit_routes

        def _create_routes_with_pwa(runtime: Any) -> list[Any]:
            base_url = config.get_option("server.baseUrlPath")
            pwa_routes = create_pwa_starlette_routes(pwa_dir=pwa_dir, base_url=base_url)
            return pwa_routes + list(orig_create_routes(runtime))

        starlette_app.create_streamlit_routes = _create_routes_with_pwa
    except ImportError:
        pass

    # 2. Hook Tornado (Streamlit < 1.53 o server.useStarlette=false)
    try:
        from streamlit.web.server import server as st_server

        orig_create_app = st_server.Server._create_app

        def _create_tornado_app_with_pwa(self: Any) -> Any:
            app = orig_create_app(self)
            base_url = config.get_option("server.baseUrlPath")
            pwa_routes = create_pwa_tornado_routes(pwa_dir=pwa_dir, base_url=base_url)
            # Insertar reglas PWA con mayor prioridad en el router por defecto de Tornado
            if hasattr(app, "wildcard_router") and hasattr(app.wildcard_router, "rules"):
                import tornado.routing

                new_rules = [
                    tornado.routing.Rule(tornado.routing.PathMatches(pattern), handler, target_kwargs=kwargs)
                    for pattern, handler, kwargs in pwa_routes
                ]
                app.wildcard_router.rules[:0] = new_rules
            return app

        st_server.Server._create_app = _create_tornado_app_with_pwa
    except ImportError:
        pass

    _HOOKS_INSTALLED = True


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)

    if "--patch-streamlit-index" in args:
        patched = patch_streamlit_index_html()
        print(f"Patched Streamlit index.html with PWA <head>: {patched}")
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
