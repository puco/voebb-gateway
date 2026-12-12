/* voebb-gateway web app shell: rail, theme, "/" search palette, More sheet, lightbox,
 * scroll restore after posts, online indicator. No framework; htmx is loaded next to it
 * for partial updates. Theme and rail state are applied before paint by the inline
 * script in base.html (localStorage "theme", "rail").
 */
(() => {
  const root = document.documentElement;
  const $ = (sel, el = document) => el.querySelector(sel);

  // ---- theme: auto -> the opposite of what the system shows -> back to auto
  document.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-theme-toggle]");
    if (!btn) return;
    const systemDark = matchMedia("(prefers-color-scheme: dark)").matches;
    const now = root.dataset.theme || (systemDark ? "dark" : "light");
    const next = now === "dark" ? "light" : "dark";
    if ((next === "dark") === systemDark) { delete root.dataset.theme; localStorage.removeItem("theme"); }
    else { root.dataset.theme = next; localStorage.setItem("theme", next); }
    syncThemeColor();
  });
  const syncThemeColor = () => {
    const meta = $('meta[name="theme-color"]');
    if (meta) meta.content = getComputedStyle(root).getPropertyValue("--paper").trim() || meta.content;
  };
  syncThemeColor();

  // ---- rail collapse
  document.addEventListener("click", (e) => {
    if (!e.target.closest("[data-rail-toggle]")) return;
    const min = root.classList.toggle("rail-min");
    localStorage.setItem("rail", min ? "min" : "");
  });

  // ---- online indicator
  const net = () => root.classList.toggle("is-offline", !navigator.onLine || !!document.body.dataset.offlineAt);
  addEventListener("online", net); addEventListener("offline", net); net();

  // ---- More sheet (phones)
  const more = $("#more-sheet");
  document.addEventListener("click", (e) => {
    if (e.target.closest("[data-more]")) { e.preventDefault(); more?.open ? more.close() : more?.showModal(); }
    else if (more?.open && e.target === more) more.close();  // backdrop
  });

  // ---- "/" search palette: jump to a page or search the catalogue
  const pal = $("#palette");
  if (pal) {
    const input = $("input", pal), list = $("ul", pal);
    const pages = [...pal.querySelectorAll("template[data-pages] a")].map((a) => a.cloneNode(true));
    const search = $("template[data-search-row]", pal).content.firstElementChild;
    let sel = 0;
    const render = () => {
      const q = input.value.trim().toLowerCase();
      const hits = pages.filter((a) => !q || a.textContent.toLowerCase().includes(q)).slice(0, 7);
      list.replaceChildren();
      if (q) {
        const row = search.cloneNode(true);
        const a = $("a", row);
        a.href = a.dataset.base + encodeURIComponent(input.value.trim());
        $("[data-q]", a).textContent = input.value.trim();
        list.append(row);
      }
      for (const a of hits) { const li = document.createElement("li"); li.append(a.cloneNode(true)); list.append(li); }
      sel = 0; mark();
    };
    const items = () => [...list.querySelectorAll("a")];
    const mark = () => items().forEach((a, i) => a.classList.toggle("sel", i === sel));
    const open = () => { if (pal.open) return; input.value = ""; render(); pal.showModal(); input.focus(); };
    input.addEventListener("input", render);
    input.addEventListener("keydown", (e) => {
      const n = items().length;
      if (e.key === "ArrowDown") { sel = (sel + 1) % n; mark(); e.preventDefault(); }
      else if (e.key === "ArrowUp") { sel = (sel - 1 + n) % n; mark(); e.preventDefault(); }
      else if (e.key === "Enter") { const a = items()[sel]; if (a) { e.preventDefault(); location.href = a.href; } }
    });
    pal.addEventListener("click", (e) => { if (e.target === pal) pal.close(); });
    document.addEventListener("click", (e) => { if (e.target.closest("[data-palette]")) { e.preventDefault(); open(); } });
    document.addEventListener("keydown", (e) => {
      const typing = e.target.closest("input, textarea, select, [contenteditable]");
      if ((e.key === "/" && !typing && !e.ctrlKey && !e.metaKey && !e.altKey) || (e.key === "k" && (e.ctrlKey || e.metaKey))) {
        e.preventDefault();
        // a page with its own search box (Search, Discover, Games) focuses that one
        const own = $("[data-search-focus]");
        if (own && e.key === "/") { own.focus(); own.select?.(); } else open();
      }
    });
  }

  // ---- covers open in a lightbox instead of a new tab (links still work without JS)
  const box = $("#lightbox");
  if (box) {
    const img = $("img", box);
    document.addEventListener("click", (e) => {
      const link = e.target.closest("a.zoom");
      if (!link || e.ctrlKey || e.metaKey || e.shiftKey) return;
      e.preventDefault(); img.src = link.href; box.showModal();
    });
    box.addEventListener("click", () => box.close());
  }

  // ---- More sheet: swipe down to close (like a native bottom sheet)
  if (more) {
    let y0 = null, dy = 0;
    more.addEventListener("touchstart", (e) => { if (more.scrollTop <= 0) { y0 = e.touches[0].clientY; dy = 0; } }, { passive: true });
    more.addEventListener("touchmove", (e) => {
      if (y0 === null) return;
      dy = Math.max(0, e.touches[0].clientY - y0);
      more.style.transform = `translateY(${dy}px)`; more.style.transition = "none";
    }, { passive: true });
    more.addEventListener("touchend", () => {
      if (y0 === null) return;
      more.style.transition = ""; y0 = null;
      if (dy > 90) { more.style.transform = "translateY(100%)"; setTimeout(() => { more.close(); more.style.transform = ""; }, 180); }
      else more.style.transform = "";
    });
  }

  // ---- buttons that post and come back to the same page keep the scroll position
  const KEY = "scroll-back", here = location.pathname + location.search;
  document.addEventListener("submit", (e) => {
    if (e.defaultPrevented || (e.target.method || "").toLowerCase() !== "post") return;
    sessionStorage.setItem(KEY, JSON.stringify({ url: here, y: scrollY, t: Date.now() }));
  });
  try {
    const saved = JSON.parse(sessionStorage.getItem(KEY) || "null");
    sessionStorage.removeItem(KEY);
    if (saved && saved.url === here && Date.now() - saved.t < 15000) {
      history.scrollRestoration = "manual";
      const go = () => scrollTo(0, saved.y);
      document.querySelectorAll("[autofocus]").forEach((el) => el.removeAttribute("autofocus"));
      const undoFocus = (ev) => { ev.target.blur?.(); go(); };
      addEventListener("focusin", undoFocus, { once: true });
      setTimeout(() => removeEventListener("focusin", undoFocus), 1000);
      go(); addEventListener("load", () => { go(); setTimeout(go, 50); }, { once: true });
    }
  } catch (_) { /* private mode */ }
})();

/* Page transitions between documents (cross-document View Transitions, Chromium 126+ / Safari 18.2+).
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
