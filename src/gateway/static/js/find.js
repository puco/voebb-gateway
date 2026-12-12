// Find area (Search, item, book, Discover, Series).
(() => {
  // "← Back" links go back in history when we came from this app (keeps the scroll position
  // and the search), otherwise they follow their href.
  document.addEventListener("click", (e) => {
    const a = e.target.closest("a[data-back]");
    if (!a || e.ctrlKey || e.metaKey || e.shiftKey || history.length < 2) return;
    try {
      if (new URL(document.referrer).origin !== location.origin) return;
    } catch { return; }
    e.preventDefault();
    history.back();
  });
})();
