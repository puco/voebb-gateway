/** The libraries map: the web app's bundled Leaflet (/web/static/leaflet, no CDN) with OSM
 * tiles printed on paper, pins by state (open / closed / ★ yours) and home. */
import { useEffect, useRef } from "react";
import type { Library } from "../api/household";
import { useI18n } from "../i18n";

/* eslint-disable @typescript-eslint/no-explicit-any */
type L = any;
declare global {
  interface Window {
    L?: L;
  }
}

/** What a pin needs: a libraries row, or a library one of an item's ways sends you to.
 * ``open_now`` colours the pin (teal); ``lines`` are extra popup lines. */
export type MapPin = Pick<Library, "name" | "short" | "lat" | "lon" | "open_now" | "fav" | "status"> &
  Partial<Pick<Library, "today" | "self_service" | "distance" | "address">> & { lines?: string[] };

let loading: Promise<L> | null = null;

function loadLeaflet(): Promise<L> {
  if (window.L) return Promise.resolve(window.L);
  if (loading) return loading;
  const add = (el: HTMLLinkElement | HTMLScriptElement) =>
    new Promise<void>((ok, fail) => {
      el.onload = () => ok();
      el.onerror = () => fail(new Error("leaflet"));
      document.head.append(el);
    });
  const css = Object.assign(document.createElement("link"), { rel: "stylesheet", href: "/web/static/leaflet/leaflet.css" });
  const js = Object.assign(document.createElement("script"), { src: "/web/static/leaflet/leaflet.js" });
  loading = Promise.all([add(css), add(js)]).then(() => window.L);
  return loading;
}

// one pin alone would zoom to street level
const FIT = { padding: [30, 30], maxZoom: 15 };

export function LibraryMap({
  rows,
  home,
  selected,
  onSelect,
  className = "",
}: {
  rows: MapPin[];
  home: number[] | null | undefined;
  selected?: string;
  onSelect?: (name: string) => void;
  className?: string;
}) {
  const { t } = useI18n();
  const el = useRef<HTMLDivElement>(null);
  const map = useRef<L>(null);
  const markers = useRef(new Map<string, L>());
  const bounds = useRef<[number, number][]>([]);
  const select = useRef(onSelect);
  useEffect(() => {
    select.current = onSelect;
  });

  useEffect(() => {
    let gone = false;
    void loadLeaflet().then((Lf) => {
      if (gone || !el.current || !Lf) return;
      const m = Lf.map(el.current, { scrollWheelZoom: true });
      map.current = m;
      const Sheet = Lf.GridLayer.extend({
        createTile() {
          const d = document.createElement("div");
          d.className = "paper-tile";
          return d;
        },
      });
      new Sheet({ zIndex: 0, className: "paper-layer", maxZoom: 19 }).addTo(m);
      Lf.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        zIndex: 1,
        className: "osm-tiles",
        attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
      }).addTo(m);
      new Sheet({ zIndex: 2, className: "grain-layer", maxZoom: 19 }).addTo(m);
      m.setView([52.52, 13.405], 11);
    });
    return () => {
      gone = true;
      map.current?.remove();
      map.current = null;
      markers.current = new Map();
    };
  }, []);

  // pins follow the rows (filters); runs again once the map exists
  const key = rows.map((r) => r.name + r.open_now + r.fav + (r.lines ?? []).join()).join("|");
  useEffect(() => {
    let gone = false;
    void loadLeaflet().then((Lf) => {
      const m = map.current;
      if (gone || !m) return;
      for (const mk of markers.current.values()) mk.remove();
      markers.current = new Map();
      const all: [number, number][] = [];
      for (const lib of rows) {
        const icon = Lf.divIcon({
          className: "lib-pin",
          html: `<span class="pin${lib.open_now ? " open" : ""}${lib.fav ? " fav" : ""}">${lib.fav ? "★" : ""}</span>`,
          iconSize: lib.fav ? [24, 24] : [14, 14],
          popupAnchor: [0, lib.fav ? -10 : -6],
          tooltipAnchor: [lib.fav ? 12 : 7, 0],
        });
        const mk = Lf.marker([lib.lat, lib.lon], { icon, riseOnHover: true, zIndexOffset: lib.fav ? 500 : lib.open_now ? 200 : 0 }).addTo(m);
        const box = document.createElement("div");
        const line = (tag: string, text: string, cls = "") => {
          const e = document.createElement(tag);
          e.textContent = text;
          if (cls) e.className = cls;
          box.append(e);
        };
        line("b", (lib.fav ? "★ " : "") + lib.short);
        line("div", lib.name, "muted small");
        line("div", lib.status, lib.open_now ? "ok" : "muted");
        if (lib.today) line("div", `${t("Today")}: ${lib.today}`, "small");
        for (const extra of lib.lines ?? []) line("div", extra, "small");
        if (lib.self_service) line("div", t("self-service now - get in with your library card"), "warn small");
        if (lib.distance || lib.address) line("div", [lib.distance, lib.address].filter(Boolean).join(" · "), "muted small");
        mk.bindPopup(box).bindTooltip((lib.fav ? "★ " : "") + lib.short, { direction: "right" });
        mk.on("click", () => select.current?.(lib.name));
        markers.current.set(lib.name, mk);
        all.push([lib.lat, lib.lon]);
      }
      if (home) {
        const mk = Lf.marker(home, {
          icon: Lf.divIcon({ className: "lib-pin", html: '<span class="pin home"></span>', iconSize: [16, 16] }),
          zIndexOffset: 1000,
        })
          .addTo(m)
          .bindTooltip(t("Home"), { direction: "right" });
        markers.current.set("\u0000home", mk);
      }
      bounds.current = all;
      if (all.length && el.current?.offsetWidth) m.fitBounds(all, FIT);
    });
    return () => {
      gone = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, home?.[0], home?.[1]]);

  useEffect(() => {
    const mk = selected ? markers.current.get(selected) : undefined;
    const m = map.current;
    if (mk && m) {
      m.setView(mk.getLatLng(), Math.max(m.getZoom(), 14));
      mk.openPopup();
    }
  }, [selected]);

  useEffect(() => {
    // the list/map switch and the window resize the container: Leaflet must measure again
    const node = el.current;
    if (!node || typeof ResizeObserver === "undefined") return;
    const watch = new ResizeObserver(() => {
      const m = map.current;
      if (!m || !node.offsetWidth) return;
      m.invalidateSize();
      if (bounds.current.length) m.fitBounds(bounds.current, FIT);
    });
    watch.observe(node);
    return () => watch.disconnect();
  }, []);

  return <div ref={el} className={"hh-map " + className} role="img" aria-label={t("Map of the VÖBB libraries")} />;
}
