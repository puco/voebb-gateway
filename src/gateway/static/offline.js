/* Offline support for the household web app (docs/WEB.md "Offline").
 *
 * - registers the service worker (/web/sw.js)
 * - shows the "Offline - as of ..." banner on pages the worker served from its cache
 * - queues trip bag ticks made without a connection and sends them when the network is back
 * - clears the offline copies on the logged-out page
 *
 * Hook for the trip page (window.voebbOffline):
 *   voebbOffline.postBag(formData)  -> enqueue and send when possible
 *   voebbOffline.pendingBag(branch) -> [{key, put}] ticks not confirmed yet, in flight included
 *                                      (re-apply them to the UI)
 *   voebbOffline.waiting(branch)    -> the ticks that could not be sent (offline, or the last
 *                                      try failed); only these show the banner and the chip, so
 *                                      a tick on its way does not flash anything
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
    if (window.caches) caches.keys().then((keys) => keys
      .filter((key) => /^(voebb-(?:pages|assets)-v\d+|pages-v2|assets-v2)$/.test(key))
      .forEach((key) => caches.delete(key)));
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
  let rejected = false;
  let stalled = false;  // the last send failed (no answer, timeout, 5xx): retried on a timer
  const when = (ms) => {
    const d = new Date(ms), today = new Date().toDateString() === d.toDateString();
    const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    return today ? time : d.toLocaleDateString([], { day: "2-digit", month: "2-digit" }) + " " + time;
  };
  const stuck = () => (navigator.onLine && !stalled ? [] : queue());
  let okTimer;
  const status = () => {
    clearTimeout(okTimer);
    const waiting = stuck().length;
    if (rejected) {
      show(text("rejected"), "off");
    } else if (at) {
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
  const send = async ({ id, ...fields }) => {
    const body = new FormData();
    for (const [k, v] of Object.entries(fields)) body.set(k, v);
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 8000);
    try {
      return await fetch("/web/trip/bag", {
        method: "POST", body, headers: { Accept: "application/json" }, signal: ctrl.signal,
      });
    } finally {
      clearTimeout(timer);
    }
  };
  const sameLoan = (a, b) => a.branch === b.branch && a.key === b.key;
  const sameChange = (a, b) => a.id
    ? a.id === b.id
    : !b.id && sameLoan(a, b) && a.put === b.put && a.csrf === b.csrf;
  let flushing = false, retryTimer, retryIn = 0;
  const retryLater = () => {
    stalled = true;
    retryIn = Math.min(retryIn ? retryIn * 2 : 2000, 60000);
    clearTimeout(retryTimer);
    retryTimer = setTimeout(() => flush(true), retryIn);
  };
  const flush = async (announce = false) => {
    if (flushing || !navigator.onLine) return;
    flushing = true;
    clearTimeout(retryTimer);
    let sent = 0;
    try {
      for (let items = queue(); items.length; items = queue()) {
        const change = items[0];
        let res;
        try { res = await send(change); } catch { retryLater(); break; }
        if (res.status >= 500) { retryLater(); break; }
        stalled = false; retryIn = 0;
        const state = res.ok ? await res.json().catch(() => null) : null;
        const accepted = typeof state?.in_bag === "boolean";
        const remaining = queue().filter((item) => !sameChange(change, item));
        save(remaining);
        if (accepted) sent += 1;
        else rejected = true;
        dispatchEvent(new CustomEvent("voebb:bag-sync", {
          detail: { change, state: accepted ? state : null },
        }));
      }
    } finally {
      flushing = false;
      status();
      dispatchEvent(new CustomEvent("voebb:bag-sync", { detail: {} }));  // chip after a retry
      if (announce && sent && !rejected && !queue().length) {
        show(text("sent", { n: sent }), "ok");
        okTimer = setTimeout(status, 4000);
      }
    }
  };

  window.voebbOffline = {
    postBag(body) {
      const fields = { ...Object.fromEntries(body.entries()), id: crypto.randomUUID?.()
        || `${Date.now()}-${Math.random()}` };
      save([...queue().filter((item) => !sameLoan(item, fields)), fields]);
      status();
      flush();
    },
    pendingBag(branch) {
      return queue().filter((t) => t.branch === branch).map((t) => ({ key: t.key, put: t.put }));
    },
    waiting(branch) {
      return stuck().filter((t) => t.branch === branch).map((t) => ({ key: t.key, put: t.put }));
    },
  };

  addEventListener("online", () => { status(); flush(true); });
  addEventListener("offline", status);
  status();
  flush(true);
})();
