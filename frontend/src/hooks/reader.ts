import { useCallback, useSyncExternalStore } from "react";
import type { Reader } from "../api/types";
import { useSession } from "./session";

/** "For": the reader the wishlist, series and item pages are about (remembered here). */
const KEY = "voebb-reader";
const listeners = new Set<() => void>();

function subscribe(fn: () => void) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function useReader(): { reader: string; readers: Reader[]; setReader: (id: string) => void } {
  const session = useSession();
  const stored = useSyncExternalStore(subscribe, () => localStorage.getItem(KEY) ?? "");
  const readers = session?.readers ?? [];
  const fallback = readers.find((r) => r.linked)?.id ?? readers[0]?.id ?? "";
  const reader = readers.some((r) => r.id === stored) ? stored : fallback;
  const setReader = useCallback((id: string) => {
    localStorage.setItem(KEY, id);
    listeners.forEach((fn) => fn());
  }, []);
  return { reader, readers, setReader };
}

export function readerName(readers: Reader[], id: string): string {
  return readers.find((r) => r.id === id)?.name ?? id;
}
