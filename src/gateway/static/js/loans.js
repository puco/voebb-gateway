/* Loans page: refresh every card in the background (POST, then poll /web/loans/refresh
 * and reload when VÖBB has answered), and closing the "Loans refreshed" panel.
 * Without JS the refresh form posts normally and the page shows the progress on reload. */
(() => {
  const live = document.querySelector(".refresh-live");
  const form = document.querySelector("form.refresh-form");
  if (!live || !form) return;
  const names = JSON.parse(live.dataset.names || "[]");
  const btn = form.querySelector("button"), lbl = btn.querySelector(".lbl"), ico = btn.querySelector(".ico");

  const show = (done, total) => {
    live.hidden = false;
    btn.disabled = true;
    ico?.classList.add("spin");
    lbl.textContent = `${done}/${total}`;
    live.querySelector(".names").textContent = names
      .map((n, i) => n + (i < done ? " ✓" : i === done ? " …" : "")).join(" · ");
    live.querySelector(".meter span").style.width = `${Math.round((100 * done) / (total || 1))}%`;
  };
  const poll = async () => {
    try {
      const j = await (await fetch("/web/loans/refresh")).json();
      if (j.running) { show(j.done, j.total); setTimeout(poll, 1500); }
      else location.reload();
    } catch (_) { setTimeout(poll, 5000); }
  };
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    show(0, names.length);
    await fetch(form.action, { method: "POST", body: new FormData(form), headers: { Accept: "application/json" } });
    poll();
  });
  if (live.dataset.running === "true") poll();

  // the result panel: closed stays closed for this result (it lives on the server until the next refresh)
  const result = document.querySelector(".refresh-result");
  if (result) {
    const key = "loans-result-closed";
    if (localStorage.getItem(key) === result.dataset.finished) result.remove();
    result.querySelector(".rr-close")?.addEventListener("click", () => {
      localStorage.setItem(key, result.dataset.finished);
      result.remove();
    });
  }
})();
