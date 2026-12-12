/* Household & System pages (readers, libraries). Loaded via {% block head %} on those pages only. */
(() => {
  "use strict";
  const wide = () => matchMedia("(min-width: 761px)").matches;

  // ---- Household: confirm deletes, "Add a reader" focuses the form
  document.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-confirm]");
    if (btn && !confirm(btn.dataset.confirm)) ev.preventDefault();
    const add = ev.target.closest("[data-add-reader]");
    if (add) {
      const input = document.querySelector("#add-reader input[name=name]");
      if (input) { ev.preventDefault(); input.scrollIntoView({ behavior: "smooth", block: "center" }); input.focus({ preventScroll: true }); }
    }
  });

  // ---- Libraries: the real Leaflet map (loaded only when the map is on screen) + the week panel
  const mapEl = document.getElementById("map");
  const dataEl = document.getElementById("lib-data");
  if (!mapEl || !dataEl) return;
  const { libs, home } = JSON.parse(dataEl.textContent);
  const markers = new Map();
  let map = null;

  const load = (tag, attrs) => new Promise((ok, fail) => {
    const el = Object.assign(document.createElement(tag), attrs);
    el.onload = ok; el.onerror = fail; document.head.append(el);
  });

  async function initMap() {
    if (map || !mapEl.offsetParent) return;  // hidden (phone list view)
    map = true;
    await Promise.all([
      load("link", { rel: "stylesheet", href: mapEl.dataset.leafletCss }),
      window.L ? null : load("script", { src: mapEl.dataset.leaflet }),
    ]);
    const L = window.L;
    map = L.map(mapEl, { scrollWheelZoom: true });
    // paper look (css/household.css): a paper + grain layer under the OSM tiles, which are
    // toned and multiplied onto it; in dark mode a grain layer over the inverted tiles
    const Sheet = L.GridLayer.extend({ createTile() { const d = document.createElement("div"); d.className = "paper-tile"; return d; } });
    new Sheet({ zIndex: 0, className: "paper-layer", maxZoom: 19 }).addTo(map);
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19, zIndex: 1, className: "osm-tiles",
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
    }).addTo(map);
    new Sheet({ zIndex: 2, className: "grain-layer", maxZoom: 19 }).addTo(map);
    const pin = (lib) => L.divIcon({
      className: "lib-pin",
      html: `<span class="pin${lib.open ? " open" : ""}${lib.fav ? " fav" : ""}">${lib.fav ? "★" : ""}</span>`,
      iconSize: lib.fav ? [24, 24] : [14, 14],
      popupAnchor: [0, lib.fav ? -10 : -6], tooltipAnchor: [lib.fav ? 12 : 7, 0],
    });
    const bounds = [];
    for (const lib of libs) {
      const marker = L.marker([lib.lat, lib.lon], { icon: pin(lib), riseOnHover: true, zIndexOffset: lib.fav ? 500 : lib.open ? 200 : 0 }).addTo(map);
      const box = document.createElement("div");
      const add = (tag, text, cls) => { const el = document.createElement(tag); el.textContent = text; if (cls) el.className = cls; box.append(el); };
      add("b", (lib.fav ? "★ " : "") + lib.short);
      add("div", lib.name, "muted small");
      add("div", lib.status, lib.open ? "ok" : "muted");
      if (lib.today) add("div", lib.today_label + ": " + lib.today, "small");
      if (lib.self_service) add("div", lib.self_service, "warn small");
      if (lib.distance) add("div", lib.distance + (lib.address ? " · " + lib.address : ""), "muted small");
      marker.bindPopup(box).bindTooltip((lib.fav ? "★ " : "") + lib.short, { direction: "right" });
      markers.set(lib.name, marker);
      bounds.push([lib.lat, lib.lon]);
    }
    if (home) {
      L.marker(home, { icon: L.divIcon({ className: "lib-pin", html: '<span class="pin home"></span>', iconSize: [16, 16] }), zIndexOffset: 1000 })
        .addTo(map).bindTooltip(mapEl.dataset.homeLabel, { direction: "right" });
    }
    if (bounds.length) map.fitBounds(bounds, { padding: [30, 30] }); else map.setView([52.52, 13.405], 11);
  }
  initMap();
  addEventListener("resize", () => { if (map && map.invalidateSize) map.invalidateSize(); else initMap(); });

  // wide screens: a row click selects the library (week panel + map) instead of unfolding it
  const panel = document.querySelector(".lib-week");
  document.addEventListener("click", (ev) => {
    const summary = ev.target.closest(".lib-row");
    if (!summary || !panel || !wide()) return;
    ev.preventDefault();
    const li = summary.closest("li.lib");
    document.querySelectorAll("li.lib.sel").forEach((el) => el.classList.remove("sel"));
    li.classList.add("sel");
    const tpl = panel.querySelector("[data-week-title-tpl]").innerHTML;
    panel.querySelector("[data-week-title]").textContent = tpl.replace("§", li.querySelector(".title > span").textContent).replace(/&amp;/g, "&");
    panel.querySelector("[data-week-body]").innerHTML = li.querySelector(".lib-more").innerHTML;
    const marker = markers.get(li.dataset.name);
    if (marker && map && map.setView) { map.setView(marker.getLatLng(), Math.max(map.getZoom(), 14)); marker.openPopup(); }
  });
})();
