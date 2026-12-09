"""Soporte Progressive Web App (PWA) para IJF SOR 2026 Assistant.

Modulo ligero de capa de presentacion (sin dependencias externas fuera de la
biblioteca estandar) que provee:
- Registro de activos PWA servidos desde la raiz (manifest, service worker, iconos).
- Inyeccion idempotente de etiquetas <head> y registro de Service Worker en index.html.
- Marcado HTML y controlador JS en el documento principal (window.parent) para el
  boton de instalacion PWA ("Instalar App"), con soporte nativo beforeinstallprompt,
  guia paso a paso para iOS/Safari y auto-ocultado en modo standalone.
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Dict, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
PWA_STATIC_DIR = ROOT_DIR / "static" / "pwa"

PWA_THEME_COLOR = "#0B1F3A"
PWA_HEAD_MARKER = "<!-- IJF-SOR-PWA-HEAD -->"

# Mapa de rutas raiz -> (archivo en static/pwa, Content-Type, cabeceras extra)
# El manifest NO se llama manifest.json: ese nombre ya lo ocupa el manifest interno (Vite) de la carpeta estatica de
# Streamlit, donde se copian estos activos en la imagen (install_pwa_static_assets). Alli Streamlit sirve todo lo que
# no es .html ni manifest.json con "Cache-Control: public, immutable, max-age=1 ano": si cambia el contenido del
# manifest o de un icono, VERSIONA SU NOMBRE (p. ej. ijf-pwa-manifest-v2.json) y actualiza sus referencias.
PWA_MANIFEST_PATH = "/ijf-pwa-manifest.json"
PWA_ASSETS: Dict[str, Tuple[str, str, Dict[str, str]]] = {
    PWA_MANIFEST_PATH: (
        "ijf-pwa-manifest.json",
        "application/manifest+json",
        {"Cache-Control": "no-cache"},
    ),
    "/service-worker.js": (
        "service-worker.js",
        "application/javascript",
        {"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    ),
    "/icon-192.png": (
        "icon-192.png",
        "image/png",
        {"Cache-Control": "public, max-age=86400"},
    ),
    "/icon-512.png": (
        "icon-512.png",
        "image/png",
        {"Cache-Control": "public, max-age=86400"},
    ),
    "/apple-touch-icon.png": (
        "apple-touch-icon.png",
        "image/png",
        {"Cache-Control": "public, max-age=86400"},
    ),
}

PWA_HEAD_SNIPPET = f"""{PWA_HEAD_MARKER}
    <link rel="manifest" href="/ijf-pwa-manifest.json" />
    <meta name="theme-color" content="{PWA_THEME_COLOR}" />
    <meta name="mobile-web-app-capable" content="yes" />
    <meta name="apple-mobile-web-app-capable" content="yes" />
    <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />
    <meta name="apple-mobile-web-app-title" content="IJF SOR" />
    <link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png" />
    <link rel="icon" type="image/png" sizes="192x192" href="/icon-192.png" />
    <script>
      (function () {{
        if (window.__ijfPwaBootstrapped) return;
        window.__ijfPwaBootstrapped = true;
        window.__ijfDeferredInstallPrompt = null;

        window.addEventListener("beforeinstallprompt", function (event) {{
          event.preventDefault();
          window.__ijfDeferredInstallPrompt = event;
          window.dispatchEvent(new CustomEvent("ijf-pwa-install-available"));
        }});

        window.addEventListener("appinstalled", function () {{
          window.__ijfDeferredInstallPrompt = null;
          window.dispatchEvent(new CustomEvent("ijf-pwa-installed"));
        }});

        if ("serviceWorker" in navigator) {{
          window.addEventListener("load", function () {{
            navigator.serviceWorker
              .register("/service-worker.js", {{ scope: "/" }})
              .catch(function (err) {{
                console.warn("[IJF-PWA] ServiceWorker registration failed:", err);
              }});
          }});
        }}
      }})();
    </script>"""


def inject_pwa_head(html_text: str) -> str:
    """Inyecta de forma idempotente las etiquetas PWA antes de </head>."""
    if not html_text or PWA_HEAD_MARKER in html_text:
        return html_text
    pattern = re.compile(r"</head>", re.IGNORECASE)
    if pattern.search(html_text):
        return pattern.sub(lambda _: f"{PWA_HEAD_SNIPPET}\n  </head>", html_text, count=1)
    return f"{PWA_HEAD_SNIPPET}\n{html_text}"


def resolve_streamlit_index_path() -> Path:
    """Devuelve la ruta al index.html estatico de la instalacion activa de Streamlit."""
    from streamlit import file_util

    return Path(file_util.get_static_dir()) / "index.html"


def patch_streamlit_index_html(index_path: Path | str | None = None) -> Path:
    """Aplica la inyeccion PWA sobre el index.html de Streamlit (idempotente)."""
    target = Path(index_path) if index_path is not None else resolve_streamlit_index_path()
    original = target.read_text(encoding="utf-8")
    updated = inject_pwa_head(original)
    if updated != original:
        target.write_text(updated, encoding="utf-8")
    return target


def _pwa_copy(lang: str) -> Dict[str, str]:
    if lang == "en":
        return {
            "btn_label": "📲 Install App",
            "btn_title": "Install IJF SOR 2026 Assistant on your device",
            "modal_title": "Install IJF SOR 2026 Assistant",
            "modal_intro": "To install this app on iOS / Safari:",
            "ios_steps": "1. Tap Share (square with upward arrow) → 2. Select 'Add to Home Screen'",
            "close_label": "Got it",
        }
    return {
        "btn_label": "📲 Instalar App",
        "btn_title": "Instalar IJF SOR 2026 Assistant en tu dispositivo",
        "modal_title": "Instalar IJF SOR 2026 Assistant",
        "modal_intro": "Para instalar esta aplicación en iOS / Safari:",
        "ios_steps": "1. Toca Compartir (cuadro con flecha arriba) → 2. Selecciona 'Agregar a pantalla de inicio'",
        "close_label": "Entendido",
    }


def get_install_button_html(lang: str = "es") -> str:
    """HTML limpio del boton PWA para insertarse directamente en el DOM principal de Streamlit."""
    copy = _pwa_copy(lang)
    btn_label = html.escape(copy["btn_label"])
    btn_title = html.escape(copy["btn_title"])
    return (
        '<div id="ijf-pwa-install-slot" class="ijf-pwa-install-slot" style="display:none;">'
        f'<button id="ijf-pwa-install-btn" type="button" class="ijf-pwa-install-btn" '
        f'title="{btn_title}" aria-label="{btn_title}">{btn_label}</button>'
        "</div>"
    )


def get_install_controller_js(lang: str = "es") -> str:
    """Controlador JS (0x0 iframe) que opera sobre window.parent y window.parent.document.

    - Captura beforeinstallprompt en el documento principal y dispara el dialogo nativo.
    - En iOS/Safari muestra un modal limpio con los 2 pasos de instalacion en doc.body.
    - Oculta automaticamente el boton si la app corre en modo standalone.
    """
    copy_json = json.dumps(_pwa_copy(lang), ensure_ascii=False)
    return f"""
<script>
(function () {{
  const COPY = {copy_json};
  const win = window.parent || window;
  const doc = win.document || document;

  win.__ijfPwaCopy = COPY;

  function isStandaloneMode() {{
    try {{
      if (win.matchMedia && win.matchMedia("(display-mode: standalone)").matches) return true;
      if (win.matchMedia && win.matchMedia("(display-mode: window-controls-overlay)").matches) return true;
      if (win.navigator && win.navigator.standalone === true) return true;
      if (doc.referrer && doc.referrer.startsWith("android-app://")) return true;
    }} catch (e) {{}}
    return false;
  }}

  function isIosOrSafari() {{
    const ua = (win.navigator && win.navigator.userAgent) || "";
    const platform = (win.navigator && win.navigator.platform) || "";
    const touchPoints = (win.navigator && win.navigator.maxTouchPoints) || 0;
    const isIOS = /iPad|iPhone|iPod/i.test(ua) || (platform === "MacIntel" && touchPoints > 1);
    const isSafari = /^((?!chrome|android|crios|fxios|edg).)*safari/i.test(ua);
    return isIOS || isSafari;
  }}

  function ensureModalStyles() {{
    if (doc.getElementById("ijf-pwa-modal-styles")) return;
    const style = doc.createElement("style");
    style.id = "ijf-pwa-modal-styles";
    style.textContent = `
      .ijf-pwa-modal-backdrop {{
        position: fixed;
        inset: 0;
        background: rgba(11, 31, 58, 0.72);
        backdrop-filter: blur(4px);
        -webkit-backdrop-filter: blur(4px);
        display: flex;
        align-items: center;
        justify-content: center;
        z-index: 999999;
        padding: 1rem;
        font-family: 'Inter', system-ui, -apple-system, sans-serif;
      }}
      .ijf-pwa-modal-card {{
        background: #0B1F3A;
        color: #F8FAFC;
        border: 1.5px solid #DAB34C;
        border-radius: 14px;
        max-width: 420px;
        width: 100%;
        padding: 1.25rem 1.35rem;
        box-shadow: 0 18px 44px rgba(0, 0, 0, 0.45);
      }}
      .ijf-pwa-modal-header {{
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 0.75rem;
        margin-bottom: 0.65rem;
      }}
      .ijf-pwa-modal-title {{
        margin: 0;
        font-size: 1.05rem;
        font-weight: 700;
        color: #ECCA6C;
      }}
      .ijf-pwa-modal-x {{
        background: transparent;
        border: none;
        color: #CBD5E1;
        font-size: 1.35rem;
        line-height: 1;
        cursor: pointer;
        padding: 0.15rem 0.35rem;
        border-radius: 6px;
      }}
      .ijf-pwa-modal-x:hover {{
        color: #FFFFFF;
        background: rgba(255, 255, 255, 0.12);
      }}
      .ijf-pwa-modal-intro {{
        margin: 0 0 0.6rem 0;
        font-size: 0.9rem;
        color: #CBD5E1;
      }}
      .ijf-pwa-modal-steps {{
        background: rgba(24, 62, 114, 0.55);
        border: 1px solid rgba(218, 179, 76, 0.4);
        border-radius: 10px;
        padding: 0.85rem 1rem;
        font-size: 0.92rem;
        line-height: 1.55;
        color: #F8FAFC;
        margin-bottom: 1rem;
      }}
      .ijf-pwa-modal-close {{
        width: 100%;
        background: #DAB34C;
        color: #0B1F3A;
        border: none;
        border-radius: 8px;
        padding: 0.6rem 1rem;
        font-size: 0.92rem;
        font-weight: 700;
        cursor: pointer;
      }}
      .ijf-pwa-modal-close:hover {{
        background: #ECCA6C;
      }}
    `;
    doc.head.appendChild(style);
  }}

  function closeIosModal() {{
    const existing = doc.getElementById("ijf-pwa-ios-modal");
    if (existing) existing.remove();
  }}

  function openIosModal() {{
    ensureModalStyles();
    closeIosModal();
    const copy = win.__ijfPwaCopy || COPY;
    const backdrop = doc.createElement("div");
    backdrop.id = "ijf-pwa-ios-modal";
    backdrop.className = "ijf-pwa-modal-backdrop";
    backdrop.setAttribute("role", "dialog");
    backdrop.setAttribute("aria-modal", "true");

    const card = doc.createElement("div");
    card.className = "ijf-pwa-modal-card";

    const header = doc.createElement("div");
    header.className = "ijf-pwa-modal-header";

    const title = doc.createElement("h3");
    title.className = "ijf-pwa-modal-title";
    title.textContent = copy.modal_title;

    const xBtn = doc.createElement("button");
    xBtn.type = "button";
    xBtn.className = "ijf-pwa-modal-x";
    xBtn.setAttribute("aria-label", copy.close_label);
    xBtn.textContent = "×";
    xBtn.addEventListener("click", closeIosModal);

    header.appendChild(title);
    header.appendChild(xBtn);

    const intro = doc.createElement("p");
    intro.className = "ijf-pwa-modal-intro";
    intro.textContent = copy.modal_intro;

    const steps = doc.createElement("div");
    steps.className = "ijf-pwa-modal-steps";
    steps.textContent = copy.ios_steps;

    const closeBtn = doc.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "ijf-pwa-modal-close";
    closeBtn.textContent = copy.close_label;
    closeBtn.addEventListener("click", closeIosModal);

    card.appendChild(header);
    card.appendChild(intro);
    card.appendChild(steps);
    card.appendChild(closeBtn);
    backdrop.appendChild(card);

    backdrop.addEventListener("click", function (ev) {{
      if (ev.target === backdrop) closeIosModal();
    }});
    doc.body.appendChild(backdrop);
  }}

  async function handleInstallClick() {{
    if (isStandaloneMode()) {{
      syncInstallButton();
      return;
    }}
    const deferred = win.__ijfDeferredInstallPrompt;
    if (deferred && typeof deferred.prompt === "function") {{
      try {{
        deferred.prompt();
        const choice = await deferred.userChoice;
        if (choice && choice.outcome === "accepted") {{
          win.__ijfDeferredInstallPrompt = null;
        }}
      }} catch (err) {{
        console.warn("[IJF-PWA] Install prompt error:", err);
      }}
      syncInstallButton();
      return;
    }}
    if (isIosOrSafari()) {{
      openIosModal();
    }}
  }}

  function syncInstallButton() {{
    const slot = doc.getElementById("ijf-pwa-install-slot");
    const btn = doc.getElementById("ijf-pwa-install-btn");
    if (!slot || !btn) return;

    if (isStandaloneMode()) {{
      slot.style.display = "none";
      return;
    }}

    const canNativeInstall = Boolean(win.__ijfDeferredInstallPrompt);
    const canShowIosGuide = isIosOrSafari();
    slot.style.display = (canNativeInstall || canShowIosGuide) ? "flex" : "none";

    if (!btn.dataset.ijfPwaBound) {{
      btn.dataset.ijfPwaBound = "true";
      btn.addEventListener("click", handleInstallClick);
    }}
  }}

  // Registrar listeners globales una sola vez en el documento principal (window.parent)
  if (!win.__ijfPwaUiListenersReady) {{
    win.__ijfPwaUiListenersReady = true;

    win.addEventListener("beforeinstallprompt", function (event) {{
      event.preventDefault();
      win.__ijfDeferredInstallPrompt = event;
      syncInstallButton();
    }});

    win.addEventListener("ijf-pwa-install-available", syncInstallButton);
    win.addEventListener("ijf-pwa-installed", syncInstallButton);
    win.addEventListener("appinstalled", function () {{
      win.__ijfDeferredInstallPrompt = null;
      syncInstallButton();
    }});

    if (win.matchMedia) {{
      const mq = win.matchMedia("(display-mode: standalone)");
      if (mq && typeof mq.addEventListener === "function") {{
        mq.addEventListener("change", syncInstallButton);
      }}
    }}

    doc.addEventListener("keydown", function (ev) {{
      if (ev.key === "Escape") closeIosModal();
    }});

    // Respaldo de registro del Service Worker si no se ejecuto desde <head>
    if (win.navigator && "serviceWorker" in win.navigator && !win.__ijfPwaBootstrapped) {{
      win.navigator.serviceWorker
        .register("/service-worker.js", {{ scope: "/" }})
        .catch(function () {{}});
    }}
  }}

  syncInstallButton();
  setInterval(syncInstallButton, 500);
}})();
</script>
"""
