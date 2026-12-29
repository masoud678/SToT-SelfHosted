/* InstaTranscribe service worker. Caches ONLY versioned static assets and the offline page.
   Never cached: /api/*, /auth/*, /admin*, /verify, /legal-docs, downloads, any non-GET request,
   and anything that is not same-origin. Transcription needs the network. */
const VERSION = "it-static-v3";
const OFFLINE_URL = "/static/offline.html";
const PRECACHE = [OFFLINE_URL, "/static/css/app.css", "/static/img/stot-wordmark.png", "/static/img/icons.svg", "/static/img/stot-logo.png",
                  "/static/icons/v3/icon-192.png"];
const NEVER = /^\/(api|auth|admin|verify|legal-docs|healthz)(\/|$)|\/static\/js\/admin/;

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(VERSION).then((c) => c.addAll(PRECACHE)));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== VERSION).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("message", (event) => {
  if (event.data === "skipWaiting") self.skipWaiting();   // sent by the page when the user taps "Reload"
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin || NEVER.test(url.pathname)) return;   // network only, untouched

  if (req.mode === "navigate") {
    // Pages always come from the network; offline shows the minimal offline message.
    event.respondWith(fetch(req).catch(() => caches.match(OFFLINE_URL)));
    return;
  }
  if (url.pathname.startsWith("/static/")) {
    // Static assets: stale-while-revalidate.
    event.respondWith(
      caches.open(VERSION).then((cache) =>
        cache.match(req).then((hit) => {
          const net = fetch(req).then((res) => {
            if (res.ok && res.type === "basic") cache.put(req, res.clone());
            return res;
          }).catch(() => hit);
          return hit || net;
        })
      )
    );
  }
});
