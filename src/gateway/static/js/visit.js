/* Visit page (trip.html): tabs without reloading, the bag (tick a row into it and out
 * again, with undo and offline queue), the Find check (poll + swap the list in) and the
 * Magazin order dialog. Every form also works without JS (plain POST + redirect). */
(() => {
  const $ = (sel, el = document) => el.querySelector(sel);
  const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;

  // ---- tabs
  const tabs = $$(".visit-tabs a[data-tab]");
  const panels = $$(".tab-panel");
  const showTab = (key) => {
    tabs.forEach((a) => { const on = a.dataset.tab === key; a.classList.toggle("on", on); a.setAttribute("aria-selected", on); });
    panels.forEach((p) => { p.hidden = p.dataset.tab !== key; });
    const url = new URL(location.href); url.searchParams.set("tab", key); history.replaceState(null, "", url);
  };
  document.addEventListener("click", (e) => {
    const a = e.target.closest(".visit-tabs a[data-tab], a[data-tab-link]");
    if (!a || e.ctrlKey || e.metaKey || e.shiftKey) return;
    e.preventDefault();
    showTab(a.dataset.tab || a.dataset.tabLink);
    if (a.hash) $(a.hash)?.scrollIntoView({ behavior: reduce ? "auto" : "smooth" });
  });

  // ---- the bag
  // Bound again after htmx swaps the Return panel (stays home, renew, empty the bag).
  let onlineBound = false, resync = () => {};
  const initBag = () => {
    const root = $(".trip-layout");
    if (!root || root.dataset.bound) return;
    root.dataset.bound = "1";
    const bar = $("#bag"), toast = $("#toast"), texts = $("#visit-texts").dataset;
    const bagList = $(".bag-rows"), undoBtn = $(".undo-last");
    const sel = (k) => `[data-key="${CSS.escape(k)}"]`;
    const titleOf = (k) => $(`.bag-row${sel(k)} .title > span`)?.textContent || "";
    let toastTimer, last = null;

    const show = (key, inBag) => {  // move the row between "still to pack" and the bag
      $$(`.pack-row${sel(key)}`).forEach((r) => { r.hidden = inBag; });
      const item = $(`.bag-row${sel(key)}`);
      if (item) { item.hidden = !inBag; if (inBag) bagList.prepend(item); }
      const left = $$(".pack-rows:not(.other) .pack-row:not([hidden])").length;
      const count = $("#left-count"); if (count) count.textContent = left;
      $(".all-packed")?.toggleAttribute("hidden", left > 0);
      const n = $$(".bag-row:not([hidden])").length, any = n > 0;
      const bagN = $(".bag-n"); if (bagN) bagN.textContent = n;
      $(".bag-empty").hidden = any;
      $$("form.clear").forEach((f) => { f.hidden = !any; });
    };
    const bump = () => { bar.classList.remove("bump"); void bar.offsetWidth; bar.classList.add("bump"); };
    const animate = (change) => {
      if (reduce || !document.startViewTransition) { change(); bump(); return; }
      let vt;
      try { vt = document.startViewTransition({ update: change, types: ["swap"] }); }  // page stays put
      catch (_) { vt = document.startViewTransition(change); }  // browsers without transition types
      vt.finished.finally(bump);
    };
    const totals = (s) => {
      $(".bag-count", bar).textContent = s.count_text;
      const fees = $(".bag-fees", bar); fees.textContent = s.fees_text; fees.hidden = !s.fees_text;
      $(".meter span", bar).style.width = s.percent + "%";
    };
    const syncChip = () => {
      const n = (window.voebbOffline?.pendingBag(root.dataset.branch) || []).length;
      const chip = $(".sync-chip", bar);
      chip.hidden = !n;
      $("span", chip).textContent = chip.dataset.text.replace("{n}", n);
    };
    const post = async (key, put) => {
      const body = new FormData();
      body.set("csrf", root.dataset.csrf); body.set("branch", root.dataset.branch);
      body.set("key", key); body.set("put", put);
      // offline.js queues the tick without a connection (null) and sends it later
      const r = window.voebbOffline ? await voebbOffline.postBag(body)
        : await fetch("/web/trip/bag", { method: "POST", body, headers: { Accept: "application/json" } });
      syncChip();
      if (r === null) return;
      if (!r.ok) throw new Error(r.status);
      totals(await r.json());
    };
    const setBag = (key, inBag, { undo = true } = {}) => {
      animate(() => show(key, inBag));
      post(key, inBag ? "in" : "out").catch(() => { show(key, !inBag); location.reload(); });
      if (!undo) return;
      last = { key, inBag };
      undoBtn.hidden = false;
      toast.querySelector(".msg").textContent = (inBag ? texts.packed : texts.out).replace("{title}", titleOf(key));
      toast.querySelector(".undo").onclick = () => { toast.hidden = true; undoLast(); };
      toast.hidden = false; clearTimeout(toastTimer);
      toastTimer = setTimeout(() => (toast.hidden = true), 6000);
    };
    const undoLast = () => {
      if (!last) return;
      setBag(last.key, !last.inBag, { undo: false });
      last = null; undoBtn.hidden = true;
    };
    undoBtn.addEventListener("click", undoLast);

    root.addEventListener("submit", (e) => {
      const form = e.target, key = form.elements.key?.value;
      if (!key || !form.action.endsWith("/web/trip/bag")) return;  // "Empty the bag", keep, renew post normally
      e.preventDefault();
      setBag(key, form.elements.put.value === "in");
    });
    // ticks made offline and not sent yet (offline.js, a deferred script that runs after this one)
    const pending = () => {
      for (const t of window.voebbOffline?.pendingBag(root.dataset.branch) || []) show(t.key, t.put === "in");
      syncChip();
    };
    if (document.readyState === "complete") pending(); else addEventListener("load", pending);
    if (!onlineBound) { onlineBound = true; addEventListener("online", () => setTimeout(() => resync(), 1500)); }
    resync = syncChip;  // the current panel's chip
  };
  initBag();
  document.addEventListener("htmx:afterSettle", initBag);

  // ---- Find: "Check now" runs in the background; the list is swapped in as answers arrive
  const find = $("#find-panel");
  if (find) {
    const q = (extra) => new URLSearchParams({ branch: find.dataset.branch, ...extra });
    let last = -1;
    const swap = async () => {
      const r = await fetch("/web/trip?" + q({ part: "find" }));
      if (r.ok) { find.innerHTML = await r.text(); window.htmx?.process(find); }
    };
    const poll = async () => {
      try {
        const j = await (await fetch("/web/trip/check?" + q({}))).json();
        if (j.done !== last || !j.running) { last = j.done; await swap(); }
        if (j.running) setTimeout(poll, 1500);
      } catch (_) { setTimeout(poll, 5000); }  // bad Wi-Fi: keep trying, slower
    };
    find.addEventListener("submit", async (e) => {
      const form = e.target.closest("form.check-now");
      if (!form) return;
      e.preventDefault();
      form.querySelector("button").disabled = true;
      await fetch(form.action, { method: "POST", body: new FormData(form), headers: { Accept: "application/json" } });
      last = -1; poll();
    });
    if ($('.find-status[data-running="true"]', find)) poll();
  }

  // ---- Magazin order: the confirm sheet opens as a dialog (htmx loads it)
  const dlg = $("#order-dialog");
  if (dlg) {
    document.body.addEventListener("htmx:afterSwap", (e) => {
      if (dlg.contains(e.detail.target) && !dlg.open) dlg.showModal();
    });
    dlg.addEventListener("click", (e) => {
      if (e.target === dlg || e.target.closest("[data-close]")) { e.preventDefault(); dlg.close(); }
    });
  }
})();
