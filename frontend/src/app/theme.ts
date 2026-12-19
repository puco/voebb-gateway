import { useSyncExternalStore } from "react";

/** Light / dark: follows the system unless chosen (stored per device). The web app keeps
 * the same choice under "theme" (static/app.js); both are written so the two stay alike. */
export type Theme = "system" | "light" | "dark";
const KEY = "voebb-theme";
const WEB_KEY = "theme";

export function storedTheme(): Theme {
  const v = localStorage.getItem(KEY) ?? localStorage.getItem(WEB_KEY);
  return v === "light" || v === "dark" ? v : "system";
}

export function applyTheme(theme: Theme): void {
  const root = document.documentElement;
  if (theme === "system") root.removeAttribute("data-theme");
  else root.setAttribute("data-theme", theme);
  for (const key of [KEY, WEB_KEY]) {
    if (theme === "system") localStorage.removeItem(key);
    else localStorage.setItem(key, theme);
  }
  listeners.forEach((fn) => fn());
}

const listeners = new Set<() => void>();

/** The chosen theme, live (rail button and More page), and how to change it. */
export function useTheme(): [Theme, (t: Theme) => void] {
  const theme = useSyncExternalStore(
    (fn) => {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
    storedTheme,
    () => "system" as Theme,
  );
  return [theme, applyTheme];
}

export const systemDark = () =>
  typeof window.matchMedia === "function" && window.matchMedia("(prefers-color-scheme: dark)").matches;

/** The rail's moon/sun button (like the web app): the opposite of what shows now, and back
 * to "system" when that is what the system shows anyway. */
export function toggledTheme(now: Theme, dark: boolean): Theme {
  const shown = now === "system" ? (dark ? "dark" : "light") : now;
  const next = shown === "dark" ? "light" : "dark";
  return (next === "dark") === dark ? "system" : next;
}
