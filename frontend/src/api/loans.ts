/** Shell and Loans page: the rail's footer, the language switch, read marks and "who read
 * it?" for returned loans (src/gateway/spa_api_loans.py). */
import { queryOptions, useMutation, useQueryClient } from "@tanstack/react-query";
import { post, api } from "./client";
import type { components } from "./schema";

type S = components["schemas"];
export type ShellInfo = S["ShellOut"];
export type LoanExtras = S["LoanExtrasOut"];
export type LoanExtra = S["LoanExtraOut"];
export type Returned = S["ReturnedOut"];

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

export type ReadVars = { reader: string; isbn?: string; title?: string; author?: string; undo?: string };

/** ✓ Read for a reader, optimistic: the mark shows at once, a refusal takes it back. */
export function useReadMark() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: ReadVars & { card: string; key: string }) =>
      post<{ marked: string }>("/loans/read", {
        reader: v.reader,
        isbn: v.isbn ?? "",
        title: v.title ?? "",
        author: v.author ?? "",
        undo: v.undo ?? "",
      }),
    onMutate: async (v) => {
      await qc.cancelQueries({ queryKey: loanExtrasQuery.queryKey });
      const before = qc.getQueryData<LoanExtras>(loanExtrasQuery.queryKey);
      qc.setQueryData<LoanExtras>(loanExtrasQuery.queryKey, (old) => (old ? setMark(old, v.card, v.key, v.reader, v.undo ? "" : "…") : old));
      return before;
    },
    onError: (_e, _v, before) => qc.setQueryData(loanExtrasQuery.queryKey, before),
    onSettled: () => qc.invalidateQueries({ queryKey: loanExtrasQuery.queryKey }),
  });
}

/** The extras with `reader`'s mark on one loan set ("" removes it). */
export function setMark(extras: LoanExtras, card: string, key: string, reader: string, mark: string): LoanExtras {
  return {
    ...extras,
    loans: extras.loans.map((l) => {
      if (l.card !== card || l.key !== key) return l;
      const marked = { ...l.marked };
      if (mark) marked[reader] = mark;
      else delete marked[reader];
      return { ...l, marked };
    }),
  };
}

/** "Who read it?": a reader, or "" for nobody. The row leaves at once. */
export function useReturnedAnswer() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { card: string; key: string; reader: string }) => post<{ marked: string }>("/loans/returned", v),
    onMutate: async (v) => {
      await qc.cancelQueries({ queryKey: loanExtrasQuery.queryKey });
      const before = qc.getQueryData<LoanExtras>(loanExtrasQuery.queryKey);
      qc.setQueryData<LoanExtras>(loanExtrasQuery.queryKey, (old) =>
        old ? { ...old, returned: old.returned.filter((r) => !(r.card === v.card && r.key === v.key)) } : old,
      );
      return before;
    },
    onError: (_e, _v, before) => qc.setQueryData(loanExtrasQuery.queryKey, before),
    onSettled: () => qc.invalidateQueries({ queryKey: loanExtrasQuery.queryKey }),
  });
}

export function useSkipAllReturned() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => post<{ skipped: number }>("/loans/returned/skip-all"),
    onSuccess: () => qc.setQueryData<LoanExtras>(loanExtrasQuery.queryKey, (old) => (old ? { ...old, returned: [] } : old)),
    onSettled: () => qc.invalidateQueries({ queryKey: loanExtrasQuery.queryKey }),
  });
}
