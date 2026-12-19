/* The app's service worker (served as /app/sw.js, scope /app/) - like the web app's
 * /web/sw.js (docs/WEB.md "Offline"), for the single-page app:
 *
 * Pages (navigations under /app/): network first with a short timeout (library Wi-Fi is
 *   bad), else the last saved app shell - the app then shows what it saved (TanStack Query
 *   keeps its data in IndexedDB). Never opened online: /app/offline.html.
 * Built files (/app/assets/, hashed), fonts and icons (/web/static/), covers (/web/cover/,
 *   /web/game-cover/): cache first.
 * Never touched: anything but GET, the JSON API and its event stream (/web/api/), login,
 *   logout, language, /api, /mcp - and /web pages (the web app's own worker has those).
 * Logout: the app deletes the voebb-app-* caches before it posts /web/logout.
 */
const VERSION = "v1";
const SHELL = "voebb-app-shell-" + VERSION, ASSETS = "voebb-app-assets-" + VERSION;
const MAX_ASSETS = 400, TIMEOUT_MS = 4000;
const INDEX = "/app/", OFFLINE = "/app/offline.html";
const ownsCache = (key) => /^voebb-app-(?:shell|assets)-v\d+$/.test(key);

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(SHELL)
      .then((c) => c.addAll([OFFLINE, INDEX].map((u) => new Request(u, { credentials: "same-origin" }))))
      .catch(() => {})
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) {
      if (ownsCache(key) && key !== SHELL && key !== ASSETS) await caches.delete(key);
    }
    await self.clients.claim();
  })());
});

self.addEventListener("message", (event) => {
  if (event.data === "clear") {
    event.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter(ownsCache).map((k) => caches.delete(k)))));
  }
});

const cacheable = (p) =>
  p.startsWith("/app/assets/") || p.startsWith("/web/static/") || p.startsWith("/web/cover/") || p.startsWith("/web/game-cover/");

self.addEventListener("fetch", (event) => {
  const req = event.request;
  const url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== location.origin) return;
  if (req.mode === "navigate" && url.pathname.startsWith("/app")) {
    event.respondWith(shell(event, req));
  } else if (cacheable(url.pathname)) {
    event.respondWith(cacheFirst(req));
  }
});

async function trim(cache, max) {
  const keys = await cache.keys();
  for (const key of keys.slice(0, Math.max(0, keys.length - max))) await cache.delete(key);
}

async function cacheFirst(req) {
  const cache = await caches.open(ASSETS);
  const hit = await cache.match(req);
  if (hit) return hit;
  const res = await fetch(req);
  if (res.ok && res.type === "basic") {
    await cache.put(req, res.clone());
    trim(cache, MAX_ASSETS);
  }
  return res;
}

/* Every client route is the same index.html: one saved copy serves them all. */
async function shell(event, req) {
  const cache = await caches.open(SHELL);
  const network = fetch(req).then(async (res) => {
    const html = (res.headers.get("content-type") || "").includes("text/html");
    if (res.ok && html && !res.redirected) await cache.put(INDEX, res.clone());
    return res;
  });
  event.waitUntil(network.catch(() => {}));
  let timer;
  const delayed = new Promise((resolve) => { timer = setTimeout(resolve, TIMEOUT_MS); });
  try {
    const response = await Promise.race([network, delayed]);
    if (response) return response;
    return (await cache.match(INDEX)) || (await network);
  } catch (err) {
    const hit = (await cache.match(INDEX)) || (await cache.match(OFFLINE));
    if (hit) return hit;
    throw err;
  } finally {
    clearTimeout(timer);
  }
}
