/* IJF SOR 2026 Assistant — Service Worker (Network-First, WebSocket-safe) */
const CACHE_NAME = "ijf-sor-pwa-v3";
// Manifest e iconos se sirven con Cache-Control immutable: si cambian, versiona su nombre (ver src/pwa_support.py).
const PRECACHE_URLS = [
  "/ijf-pwa-manifest.json",
  "/icon-192.png",
  "/icon-512.png",
  "/apple-touch-icon.png"
];

// Rutas internas de Streamlit y tiempo real que NUNCA deben ser interceptadas por el SW.
const BYPASS_PREFIXES = [
  "/_stcore/",
  "/media/",
  "/component/",
  "/healthz",
  "/st-metrics",
  "/oauth2callback",
  "/auth/"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE_NAME)
      .then((cache) => cache.addAll(PRECACHE_URLS))
      .catch(() => undefined)
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((key) => key !== CACHE_NAME)
            .map((key) => caches.delete(key))
        )
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const { request } = event;

  // Nunca interceptar metodos distintos de GET ni WebSockets/upgrade.
  if (request.method !== "GET") {
    return;
  }

  const upgradeHeader = request.headers.get("upgrade");
  if (upgradeHeader && upgradeHeader.toLowerCase() === "websocket") {
    return;
  }

  const url = new URL(request.url);

  // Solo gestionar mismo origen (http/https) y excluir rutas internas de Streamlit.
  if (url.origin !== self.location.origin) {
    return;
  }
  if (BYPASS_PREFIXES.some((prefix) => url.pathname.startsWith(prefix))) {
    return;
  }

  // Estrategia Network-First segura: siempre intenta red primero; si falla, sirve desde cache.
  event.respondWith(
    fetch(request)
      .then((networkResponse) => {
        if (
          networkResponse &&
          networkResponse.ok &&
          networkResponse.type === "basic"
        ) {
          const responseClone = networkResponse.clone();
          caches
            .open(CACHE_NAME)
            .then((cache) => cache.put(request, responseClone))
            .catch(() => undefined);
        }
        return networkResponse;
      })
      .catch(() =>
        caches.match(request).then((cachedResponse) => {
          if (cachedResponse) {
            return cachedResponse;
          }
          if (request.mode === "navigate") {
            return new Response(
              "<!DOCTYPE html><html lang='es'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>IJF SOR 2026 — Sin conexión</title><style>body{font-family:system-ui,sans-serif;background:#0B1F3A;color:#F8FAFC;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;padding:1.5rem;text-align:center}.card{max-width:420px;border:1px solid rgba(218,179,76,.45);border-radius:14px;padding:1.5rem;background:rgba(19,49,92,.75)}h1{font-size:1.25rem;margin:0 0 .5rem;color:#ECCA6C}p{font-size:.95rem;line-height:1.5;margin:0}</style></head><body><div class='card'><h1>IJF SOR 2026 Assistant</h1><p>Sin conexión a internet en este momento. Verifica tu red y recarga la aplicación para continuar consultando el reglamento.</p></div></body></html>",
              {
                status: 503,
                headers: { "Content-Type": "text/html; charset=utf-8" }
              }
            );
          }
          return Response.error();
        })
      )
  );
});
