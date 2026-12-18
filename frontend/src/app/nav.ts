/** Which way the last navigation went, for the page transition: "back" after the browser's
 * back/forward, "fade" between the tab roots, else "push". */
export const TABS = ["/loans", "/visit", "/wishlist", "/search", "/more"] as const;

let popped = false;
if (typeof window !== "undefined") window.addEventListener("popstate", () => (popped = true));

export type Direction = "push" | "back" | "fade";

export function tabOf(path: string): string | undefined {
  return TABS.find((t) => path === t || path.startsWith(t + "/"));
}

export function directionFor(from: string | undefined, to: string): Direction {
  const wasPop = popped;
  popped = false;
  if (from === undefined) return "fade";
  const a = tabOf(from);
  const b = tabOf(to);
  if ((TABS as readonly string[]).includes(to) && (TABS as readonly string[]).includes(from)) return "fade";
  if (a && b && a !== b) return "fade";
  return wasPop ? "back" : "push";
}
