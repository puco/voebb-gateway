import { useSyncExternalStore } from "react";

/** The desktop layout (sidebar rail, tables) starts here; below it the phone layout. */
export const DESKTOP_QUERY = "(min-width: 1024px)";

const matches = () => typeof window.matchMedia === "function" && window.matchMedia(DESKTOP_QUERY).matches;

function subscribe(fn: () => void) {
  if (typeof window.matchMedia !== "function") return () => {};
  const mq = window.matchMedia(DESKTOP_QUERY);
  mq.addEventListener("change", fn);
  return () => mq.removeEventListener("change", fn);
}

/** True at >= 1024 px (for components that differ, not only in CSS). */
export function useDesktop(): boolean {
  return useSyncExternalStore(
    subscribe,
    matches,
    () => false,
  );
}
