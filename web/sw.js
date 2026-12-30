/* Sepian service worker — makes the web interface installable as an app.
 *
 * Only the shell is cached (HTML, CSS, JS, icons). /api, /ws and /login always
 * go to the network, so a phone can never show stale assistant state, and a
 * navigation is network-first so an updated UI lands as soon as it is served.
 * The one exception is being offline: then the last good shell is used.
 */
const CACHE = "sepian-shell-v116";
const SHELL = [
  "/",
  "/static/app.css?v=78",
  "/static/app.js?v=134",
  "/static/house.css?v=19",
  "/static/house.js?v=20",
  "/static/launchbar.js?v=9",
  "/static/kiosk.css?v=1",
  "/static/kiosk.js?v=1",
  "/static/blink.css?v=2",
  "/static/blink.js?v=5",
  "/static/blink-mark.svg",
  "/static/wyze.css?v=2",
  "/static/wyze.js?v=4",
  "/static/wyze-mark.svg",
  "/static/homo.css?v=2",
  "/static/homo.js?v=7",
  "/static/homo-mark.png",
  "/static/files.css?v=1",
  "/static/files.js?v=2",
  "/static/file-roller-mark.svg",
  "/static/coder.css?v=2",
  "/static/coder.js?v=3",
  "/static/coder-mark.svg",
  "/static/vision.css?v=1",
  "/static/vision.js?v=1",
  "/static/vision-mark.svg",
  "/static/tunes.css?v=2",
  "/static/tunes-playlists.js?v=1",
  "/static/tunes.js?v=4",
  "/static/tunes-mark.svg",
  "/static/tunes-mark.png",
  "/static/memory.css?v=1",
  "/static/memory.js?v=2",
  "/static/memory-mark.svg",
  "/static/terminal.css?v=1",
  "/static/terminal.js?v=1",
  "/static/vendor/xterm/xterm.css",
  "/static/vendor/xterm/xterm.js",
  "/static/vendor/xterm/addon-fit.js",
  "/static/manifest.webmanifest",
  "/static/icons/icon-192.png?v=2",
  "/static/icons/icon-512.png?v=2",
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

const NETWORK_ONLY = /^\/(api|ws|login|homo|files|coder|vision|tunes|memory|terminal|write)(\/|$)/;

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
        // Never cache the 401 token page as if it were the app shell. HoMo
        // has its own page; a navigation there must not replace Sepian's
        // cached shell at "/".
        if (fresh.ok && url.pathname === "/") {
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
