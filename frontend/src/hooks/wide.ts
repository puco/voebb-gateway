import { useSyncExternalStore } from "react";

/** The desktop layout (>= 1024 px): pages that show more side by side switch on this. */
export const WIDE = "(min-width: 1024px)";

function subscribe(fn: () => void) {
  const mq = window.matchMedia?.(WIDE);
  mq?.addEventListener("change", fn);
  return () => mq?.removeEventListener("change", fn);
}

export function useWide(): boolean {
  return useSyncExternalStore(
    subscribe,
    () => !!window.matchMedia?.(WIDE).matches,
    () => false,
  );
}
