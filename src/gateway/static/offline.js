/* Offline support for the household web app (docs/WEB.md "Offline").
 *
 * - registers the service worker (/web/sw.js)
 * - shows the "Offline - as of ..." banner on pages the worker served from its cache
 * - queues trip bag ticks made without a connection and sends them when the network is back
 * - clears the offline copies on the logged-out page
 *
 * Hook for the trip page (window.voebbOffline):
 *   voebbOffline.postBag(formData)  -> Promise<Response|null>; null = queued, sent later
 *   voebbOffline.pendingBag(branch) -> [{key, put}] ticks still waiting (re-apply them to the UI)
 * Texts come translated from the banner element's data attributes (base.html).
 */
(() => {
  const QUEUE = "voebb-bag-queue";
  const banner = document.getElementById("offline-banner");
  const text = (name, vars = {}) =>
    (banner?.dataset[name] || "").replace(/\{(\w+)\}/g, (_, k) => vars[k] ?? "");

  if ("serviceWorker" in navigator && window.isSecureContext) {
    navigator.serviceWorker.register("/web/sw.js", { scope: "/web/" }).catch(() => {});
  }

  // ---- logged out: nothing personal stays on the device
  if (document.getElementById("clear-offline")) {
    localStorage.removeItem(QUEUE);
    if (window.caches) caches.keys().then((keys) => keys.forEach((k) => caches.delete(k)));
    navigator.serviceWorker?.controller?.postMessage("clear");
  }

  // ---- banner
  const show = (message, kind = "") => {
    if (!banner) return;
    banner.textContent = message;
    banner.className = "offline-banner " + kind;
    banner.hidden = !message;
  };
  const at = Number(document.body.dataset.offlineAt || 0);
  const when = (ms) => {
    const d = new Date(ms), today = new Date().toDateString() === d.toDateString();
    const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    return today ? time : d.toLocaleDateString([], { day: "2-digit", month: "2-digit" }) + " " + time;
  };
  const status = () => {
    const waiting = queue().length;
    if (at) {
      show(text("offline", { time: when(at) }) + (waiting ? " · " + text("queued", { n: waiting }) : ""), "off");
    } else if (waiting) {
      show(text("queued", { n: waiting }), "off");
    } else if (!navigator.onLine) {
      show(text("nonet"), "off");
    } else {
      show("");
    }
  };

  // ---- bag queue (put=in/out is idempotent, so replaying is safe)
  const queue = () => {
    try { return JSON.parse(localStorage.getItem(QUEUE) || "[]"); } catch { return []; }
  };
  const save = (items) => {
    if (items.length) localStorage.setItem(QUEUE, JSON.stringify(items));
    else localStorage.removeItem(QUEUE);
  };
  const send = (fields) => {
    const body = new FormData();
    for (const [k, v] of Object.entries(fields)) body.set(k, v);
    return fetch("/web/trip/bag", { method: "POST", body, headers: { Accept: "application/json" } });
  };
  let flushing = false;
  const flush = async () => {
    if (flushing || !navigator.onLine) return;
    flushing = true;
    let sent = 0;
    try {
      for (let items = queue(); items.length; items = queue()) {
        let res;
        try { res = await send(items[0]); } catch { break; }  // still no network
        if (!res.ok && res.status >= 500) break;  // try again later
        save(queue().slice(1));  // sent - or refused (old session, 4xx): drop it either way
        sent += 1;
      }
    } finally {
      flushing = false;
      status();
      if (sent && !queue().length) show(text("sent", { n: sent }), "ok");
    }
  };

  window.voebbOffline = {
    async postBag(body) {
      const fields = Object.fromEntries(body.entries());
      const enqueue = () => {
        const items = queue().filter((t) => !(t.branch === fields.branch && t.key === fields.key));
        save([...items, fields]);  // the newest tick for an item wins
        status();
        return null;
      };
      if (!navigator.onLine) return enqueue();
      try {
        const ctrl = new AbortController(), timer = setTimeout(() => ctrl.abort(), 8000);
        const res = await fetch("/web/trip/bag", {
          method: "POST", body, headers: { Accept: "application/json" }, signal: ctrl.signal,
        });
        clearTimeout(timer);
        if (res.status >= 500) return enqueue();
        return res;
      } catch {
        return enqueue();
      }
    },
    pendingBag(branch) {
      return queue().filter((t) => t.branch === branch).map((t) => ({ key: t.key, put: t.put }));
    },
  };

  addEventListener("online", () => { status(); flush(); });
  addEventListener("offline", status);
  status();
  flush();
})();
