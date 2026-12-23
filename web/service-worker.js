const CACHE_NAME = "vax-shell-v17";
const SHELL = ["/", "/web/app.css", "/web/app.js", "/web/icon.svg", "/manifest.webmanifest"];
self.addEventListener("install", event => {
  event.waitUntil(caches.open(CACHE_NAME).then(cache => cache.addAll(SHELL)));
  self.skipWaiting();
});
self.addEventListener("activate", event => {
  event.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(key => key !== CACHE_NAME).map(key => caches.delete(key)))));
  self.clients.claim();
});
self.addEventListener("fetch", event => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== self.location.origin) return;
  // API, docs and health answers are never cached: stale approvals,
  // metrics or readiness would mislead more than an honest failure.
  if (url.pathname.startsWith("/v1/") || url.pathname === "/docs" ||
      url.pathname.startsWith("/openapi") || url.pathname === "/health" ||
      url.pathname === "/ready") return;
  if (request.mode === "navigate") {
    // Network first for the page itself so a new deploy shows up at
    // once; the cached shell is only the offline fallback.
    event.respondWith(
      fetch(request)
        .then(response => {
          const copy = response.clone();
          caches.open(CACHE_NAME).then(cache => cache.put("/", copy));
          return response;
        })
        .catch(() => caches.match("/")));
    return;
  }
  if (SHELL.includes(url.pathname)) {
    // Network first for shell assets too, so a new design/logo reaches
    // phones immediately after a deploy; cache is only the offline
    // fallback when the network fails.
    event.respondWith(
      fetch(request)
        .then(response => {
          if (response.ok) {
            const copy = response.clone();
            caches.open(CACHE_NAME).then(cache => cache.put(url.pathname, copy));
          }
          return response;
        })
        .catch(() => caches.match(url.pathname)));
  }
});
