/* Wishlist page (wishlist.html): "Check now" runs in the background (POST /web/wishlist/check);
 * this polls GET /web/wishlist/check and swaps the live block (status, filters, list) in as
 * answers arrive. Rows that turned "on the shelf" light up. Without JS the form posts and
 * redirects back, and the page reloads itself while the check runs (<noscript> refresh). */
(() => {
  const live = document.getElementById("wl-live");
  if (!live) return;
  const params = () => new URLSearchParams(location.search);
  const states = () => new Map([...live.querySelectorAll("[data-key]")].map((el) => [el.dataset.key, el.dataset.st]));
  let last = -1;

  const swap = async () => {
    const before = states();
    const r = await fetch(location.pathname + location.search);  // cached data only, 0 VÖBB requests
    if (!r.ok) return;
    const fresh = new DOMParser().parseFromString(await r.text(), "text/html").getElementById("wl-live");
    if (!fresh) return;
    live.replaceChildren(...fresh.childNodes);
    window.htmx?.process(live);
    for (const el of live.querySelectorAll('[data-st="shelf"], [data-st="magazin"]')) {
      const was = before.get(el.dataset.key);
      if (was && was !== el.dataset.st) el.classList.add("wl-new");
    }
  };

  const poll = async () => {
    try {
      const q = new URLSearchParams({ reader: params().get("reader") || "" });
      const j = await (await fetch("/web/wishlist/check?" + q)).json();
      if (j.done !== last || !j.running) { last = j.done; await swap(); }
      if (j.running) setTimeout(poll, 1500);
    } catch (_) { setTimeout(poll, 5000); }  // bad Wi-Fi: keep trying, slower
  };

  live.addEventListener("submit", async (e) => {
    const form = e.target.closest("form.wl-check-form");
    if (!form) return;
    e.preventDefault();
    form.querySelector("button").disabled = true;
    try {
      await fetch(form.action, { method: "POST", body: new FormData(form), headers: { Accept: "application/json" } });
    } catch (_) { form.submit(); return; }  // offline etc.: the plain POST shows what happened
    last = -1; poll();
  });
  if (live.querySelector('.wl-check[data-running="true"]')) poll();
})();
