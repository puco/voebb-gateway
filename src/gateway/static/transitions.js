/* Page transitions between documents - loaded blocking in <head>: pagereveal fires before
 * deferred scripts run.
 * (cross-document View Transitions, Chromium 126+ / Safari 18.2+).
 * The kind depends on where you go, like a native app:
 *   push - into a detail page (item, book, series, order...): slides in from the right
 *   back - out of it, or the browser's back: slides away to the right
 *   tab  - between the main places (rail / tab bar): a short crossfade
 * Set on both sides (pageswap on the old page, pagereveal on the new) as transition types.
 */
(() => {
  const ROOTS = ["/web/", "/web/trip", "/web/wishlist", "/web/search", "/web/discover", "/web/games", "/web/reading",
                 "/web/readers", "/web/cards", "/web/libraries", "/web/status", "/web/pickup"];
  const depth = (url) => {
    const p = new URL(url, location.href).pathname;
    return ROOTS.includes(p) || ROOTS.includes(p.replace(/\/$/, "")) ? 0 : 1;
  };
  const kind = (from, to, traverse, backwards) => {
    if (!from || !to) return null;
    if (new URL(from).pathname === new URL(to).pathname) return null;  // a post coming back: no animation
    const a = depth(from), b = depth(to);
    if (traverse) return a === 0 && b === 0 ? "tab" : backwards ? "back" : "push";
    if (b > a) return "push";
    if (b < a) return "back";
    return a === 0 ? "tab" : "push";
  };
  addEventListener("pageswap", (e) => {
    const act = e.activation;
    if (!e.viewTransition || !act) return;
    const backwards = act.navigationType === "traverse" && act.entry.index < (act.from?.index ?? 0);
    const k = kind(location.href, act.entry.url, act.navigationType === "traverse", backwards);
    if (k) e.viewTransition.types.add(k);
  });
  addEventListener("pagereveal", (e) => {
    const act = window.navigation?.activation;
    if (!e.viewTransition || !act) return;
    const backwards = act.navigationType === "traverse" && act.entry.index < (act.from?.index ?? 0);
    const k = kind(act.from?.url, location.href, act.navigationType === "traverse", backwards);
    document.documentElement.dataset.vt = k || "none";  // last transition kind (tests read it)
    if (k) e.viewTransition.types.add(k); else e.viewTransition.skipTransition();
  });
})();
