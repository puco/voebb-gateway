import { createContext, useContext } from "react";

/** "Pankow: Bibliothek am Wasserturm" → "Bibliothek am Wasserturm" (without the server's names). */
export function shortBranch(branch: string): string {
  return branch.replace(/^[^:]+:\s*/, "");
}

/** The server's short library names ("Wasserturm", "KiJuBi") for the page's data. */
export const ShortNames = createContext<Record<string, string>>({});

export function useShortName(): (branch: string) => string {
  const names = useContext(ShortNames);
  return (branch) => names[branch] ?? shortBranch(branch);
}
