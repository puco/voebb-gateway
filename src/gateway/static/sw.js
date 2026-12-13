/* voebb-gateway service worker (served as /web/sw.js, scope /web/) - docs/WEB.md "Offline".
 *
 * Pages: network first with a short timeout (library Wi-Fi is bad), else the last copy we saw,
 *        marked with the time it was fetched (<body data-offline-at>) so the page shows a banner.
 * Covers + static files: cache first.
 * Never cached: anything but GET, login/logout/auth, language switch, JSON endpoints, /api, /mcp.
 * Logout clears every cache (the logged-out page posts "clear").
 */
const VERSION = "v3";
const PAGES = "voebb-pages-" + VERSION, ASSETS = "voebb-assets-" + VERSION;
const MAX_PAGES = 60, MAX_ASSETS = 400, TIMEOUT_MS = 4000;
const OFFLINE_URL = "/web/offline";
const NEVER = [/^\/web\/(login|logout|auth\/|lang\/|sw\.js)/, /^\/api\//, /^\/mcp/];
const ownsCache = (key) => /^(voebb-(?:pages|assets)-v\d+|pages-v2|assets-v2)$/.test(key);

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(PAGES).then((c) => c.add(new Request(OFFLINE_URL, { credentials: "same-origin" })))
      .catch(() => {}).then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) {
      if (ownsCache(key) && key !== PAGES && key !== ASSETS) await caches.delete(key);
    }
    await self.clients.claim();
  })());
});

self.addEventListener("message", (event) => {
  if (event.data === "clear") {
    event.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter(ownsCache).map((k) => caches.delete(k)))));
  }
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  const url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== location.origin) return;
  if (!url.pathname.startsWith("/web") || NEVER.some((re) => re.test(url.pathname))) return;
  if (url.pathname.startsWith("/web/cover/") || url.pathname.startsWith("/web/static/")) {
    event.respondWith(cacheFirst(req));
  } else if (req.mode === "navigate") {
    event.respondWith(networkFirst(event, req));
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

async function networkFirst(event, req) {
  const cache = await caches.open(PAGES);
  const network = fetch(req).then(async (res) => {
    const html = (res.headers.get("content-type") || "").includes("text/html");
    const login = new URL(res.url || req.url).pathname.startsWith("/web/login");
    if (res.ok && html && !login && !res.redirected) {
      const headers = new Headers(res.headers);
      headers.set("x-fetched-at", String(Date.now()));
      const body = await res.clone().blob();
      await cache.delete(req.url);  // re-insert: the newest goes to the end (trim drops the oldest)
      await cache.put(req.url, new Response(body, { status: res.status, headers }));
      trim(cache, MAX_PAGES);
    }
    return res;
  });
  event.waitUntil(network.catch(() => {}));  // a slow answer still refreshes the cache
  let timer;
  const delayed = new Promise((resolve) => { timer = setTimeout(resolve, TIMEOUT_MS); });
  try {
    const response = await Promise.race([network, delayed]);
    if (response) return response;
    const hit = await cache.match(req.url);
    if (hit) return marked(hit);
    return await network;
  } catch (err) {
    const hit = await cache.match(req.url);
    if (hit) return marked(hit);
    const offline = await cache.match(OFFLINE_URL);
    if (offline) return offline;
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

async function marked(res) {
  const at = res.headers.get("x-fetched-at") || "";
  const text = (await res.text()).replace("<body", `<body data-offline-at="${at}"`);
  const headers = new Headers(res.headers);
  headers.delete("content-length");
  return new Response(text, { status: 200, headers });
}
