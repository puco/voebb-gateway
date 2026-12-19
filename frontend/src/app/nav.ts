/** The app's places: the phone tab bar, the desktop rail (like the web app's, base.html),
 * the "/" palette and the More page - and which way a navigation went, for the page
 * transition: "back" after the browser's back/forward, "fade" between the tab roots,
 * else "push". */
export const TABS = ["/loans", "/visit", "/wishlist", "/search", "/more"] as const;

export type NavItem = {
  to: string;
  /** English label: t(label) */
  label: string;
  icon: string;
  /** The web app's page, used while the app has no route for it yet */
  classic: string;
};

/** Rail groups: today, FIND, HOUSEHOLD (the web app's order). */
export const NAV_TODAY: NavItem[] = [
  { to: "/loans", label: "Loans", icon: "book-open", classic: "/web/" },
  { to: "/visit", label: "Visit", icon: "map-pin", classic: "/web/trip" },
];
export const NAV_FIND: NavItem[] = [
  { to: "/search", label: "Search", icon: "search", classic: "/web/search" },
  { to: "/discover", label: "Discover", icon: "sparkles", classic: "/web/discover" },
  { to: "/wishlist", label: "Wishlist", icon: "heart", classic: "/web/wishlist" },
  { to: "/games", label: "Games", icon: "gamepad-2", classic: "/web/games" },
  { to: "/reading", label: "Reading", icon: "book-check", classic: "/web/reading" },
];
export const NAV_HOME: NavItem[] = [
  { to: "/readers", label: "Household", icon: "users", classic: "/web/readers" },
  { to: "/cards", label: "Cards", icon: "id-card", classic: "/web/cards" },
  { to: "/libraries", label: "Libraries", icon: "library", classic: "/web/libraries" },
];
/** Not in the rail, but in the palette and on the More page. */
export const NAV_MORE: NavItem[] = [
  { to: "/series", label: "Series", icon: "library-big", classic: "/web/series" },
  { to: "/pickup", label: "Pick up", icon: "package", classic: "/web/trip?tab=find" },
  { to: "/renew", label: "Renew loans", icon: "calendar-clock", classic: "/web/" },
  { to: "/status", label: "Status", icon: "shield-check", classic: "/web/status" },
];
export const NAV_ALL: NavItem[] = [...NAV_TODAY, ...NAV_FIND, ...NAV_HOME, ...NAV_MORE];

/** Is `to` the page shown at `path` (sub pages included: /item/X belongs to no rail entry)? */
export function isOn(to: string, path: string): boolean {
  if (to === "/loans") return path === "/loans" || path === "/renew" || path === "/";
  return path === to || path.startsWith(to + "/");
}

/** Palette: pages whose label (translated) contains the query, at most `max`. */
export function matchPages<T extends { label: string }>(pages: T[], query: string, max = 7): T[] {
  const q = query.trim().toLowerCase();
  return pages.filter((p) => !q || p.label.toLowerCase().includes(q)).slice(0, max);
}

let popped = false;
if (typeof window !== "undefined") window.addEventListener("popstate", () => (popped = true));

export type Direction = "push" | "back" | "fade";

export function tabOf(path: string): string | undefined {
  return TABS.find((t) => path === t || path.startsWith(t + "/"));
}

const ROOTS = new Set<string>([...TABS, ...NAV_ALL.map((n) => n.to)]);

export function directionFor(from: string | undefined, to: string): Direction {
  const wasPop = popped;
  popped = false;
  if (from === undefined) return "fade";
  const a = tabOf(from);
  const b = tabOf(to);
  if (ROOTS.has(to) && ROOTS.has(from)) return "fade";
  if (a && b && a !== b) return "fade";
  return wasPop ? "back" : "push";
}
