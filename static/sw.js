/* Gift Log service worker: network-first app shell with an offline fallback.
   API calls and photos are never cached here. */
const CACHE = "giftlog-shell-v10";
const SHELL = ["/", "/app.js", "/style.css", "/manifest.webmanifest",
  "/icons/icon-192.png", "/icons/icon-512.png"];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE)
      .then((c) => Promise.all(SHELL.map((u) =>
        fetch(u, { credentials: "same-origin" })
          .then((r) => (r.ok && r.type === "basic" ? c.put(u, r) : null))
          .catch(() => null))))
      .then(() => self.skipWaiting()));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()));
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== location.origin) return;
  if (url.pathname.startsWith("/api/") || url.pathname.startsWith("/photos/")) return;

  const key = req.mode === "navigate" ? "/" : url.pathname;
  if (req.mode !== "navigate" && !SHELL.includes(key)) return;

  event.respondWith(
    fetch(req)
      .then((res) => {
        // Only cache real app responses, never a proxy login redirect.
        if (res.ok && res.type === "basic" && !res.redirected) {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(key, copy));
        }
        return res;
      })
      .catch(() => caches.match(key).then((r) => r || Response.error())));
});
