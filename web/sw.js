/* Sepian service worker — makes the web interface installable as an app.
 *
 * Only the shell is cached (HTML, CSS, JS, icons). /api, /ws and /login always
 * go to the network, so a phone can never show stale assistant state, and a
 * navigation is network-first so an updated UI lands as soon as it is served.
 * The one exception is being offline: then the last good shell is used.
 */
const CACHE = "sepian-shell-v23";
const SHELL = [
  "/",
  "/static/app.css?v=22",
  "/static/app.js?v=23",
  "/static/manifest.webmanifest",
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    // A single missing asset must not fail the whole install.
    await Promise.all(SHELL.map((url) =>
      cache.add(new Request(url, { cache: "reload" })).catch(() => {})));
    await self.skipWaiting();
  })());
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    const names = await caches.keys();
    await Promise.all(
      names.filter((n) => n !== CACHE).map((n) => caches.delete(n)));
    await self.clients.claim();
  })());
});

const NETWORK_ONLY = /^\/(api|ws|login)(\/|$)/;

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (NETWORK_ONLY.test(url.pathname)) return;

  if (req.mode === "navigate") {
    event.respondWith((async () => {
      try {
        const fresh = await fetch(req);
        // Never cache the 401 token page as if it were the app shell.
        if (fresh.ok) {
          const cache = await caches.open(CACHE);
          cache.put("/", fresh.clone());
        }
        return fresh;
      } catch (err) {
        const cached = await caches.match("/");
        if (cached) return cached;
        throw err;
      }
    })());
    return;
  }

  event.respondWith((async () => {
    const cached = await caches.match(req);
    if (!cached) return fetch(req);
    // Serve fast, refresh in the background.
    fetch(req).then((fresh) => {
      if (fresh.ok) caches.open(CACHE).then((c) => c.put(req, fresh));
    }).catch(() => {});
    return cached;
  })());
});
