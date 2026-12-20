/** Shell and Loans page: the rail's footer, the language switch and the Loans extras
 * (src/gateway/spa_api_loans.py). The ✓ Read and "who read it?" writes: reading.ts. */
import { queryOptions, useMutation, useQueryClient } from "@tanstack/react-query";
import { post, api } from "./client";
import type { components } from "./schema";

type S = components["schemas"];
export type ShellInfo = S["ShellOut"];
export type LoanExtras = S["LoanExtrasOut"];
export type LoanExtra = S["LoanExtraOut"];

export const shellQuery = queryOptions({
  queryKey: ["shell"],
  queryFn: () => api<ShellInfo>("/shell"),
  staleTime: 30_000,
  refetchInterval: 60_000,
});

export const loanExtrasQuery = queryOptions({
  queryKey: ["loans", "extras"],
  queryFn: () => api<LoanExtras>("/loans/extras"),
});

/** EN / DE / SK: the web app's cookie too, then every text again (server texts included). */
export function useSetLanguage() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (code: string) => post<{ language: string }>("/language", { code }),
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: ["session"] });
      void qc.invalidateQueries();
    },
  });
}
