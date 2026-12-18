import { useEffect, useRef, useState } from "react";

/** Keys whose signature changed since the last data (e.g. a new due date): they flash for
 * 1.2 s. The first render flashes nothing. */
export function useFlash<T>(items: T[] | undefined, key: (x: T) => string, sig: (x: T) => string): Set<string> {
  const seen = useRef<Map<string, string> | null>(null);
  const [flash, setFlash] = useState<Set<string>>(new Set());
  useEffect(() => {
    if (!items) return;
    const now = new Map(items.map((x) => [key(x), sig(x)]));
    const before = seen.current;
    seen.current = now;
    if (!before) return;
    const changed = [...now].filter(([k, s]) => before.has(k) && before.get(k) !== s).map(([k]) => k);
    if (!changed.length) return;
    setFlash(new Set(changed));
    const id = window.setTimeout(() => setFlash(new Set()), 1300);
    return () => window.clearTimeout(id);
  }, [items, key, sig]);
  return flash;
}
