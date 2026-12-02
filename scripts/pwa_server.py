#!/usr/bin/env python3
"""Lanzador PWA para Streamlit (Starlette / Uvicorn ASGI).

Envuelve la aplicacion ASGI de Streamlit mediante un middleware ASGI 3 puro
(PwaAsgiMiddleware) que:
  - Sirve /manifest.json, /service-worker.js, /icon-192.png, /icon-512.png y
    /apple-touch-icon.png directamente desde la raiz con su Content-Type oficial
    y cabeceras de cache adecuadas.
  - Inyecta las etiquetas <head> PWA y el registro del Service Worker en / y
    /index.html.
  - Deja pasar intactos los WebSockets (/_stcore/stream), lifespan, /_stcore/*,
    /media/*, /static/* y cualquier peticion no GET/HEAD.

No depende de atributos privados obsoletos de Tornado (como Server._create_app),
por lo que es plenamente compatible con Streamlit >= 1.53 (Starlette + Uvicorn).

Uso:
  - En produccion / Docker:
      python scripts/pwa_server.py app.py --server.address=0.0.0.0 --server.port=8501
  - Parcheo idempotente de respaldo en build de imagen Docker:
      python scripts/pwa_server.py --patch-streamlit-index
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Sequence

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
