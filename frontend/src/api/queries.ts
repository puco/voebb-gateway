import { queryOptions } from "@tanstack/react-query";
import { api } from "./client";
import type { Loans, Session, Visit } from "./types";

export const sessionQuery = queryOptions({
  queryKey: ["session"],
  queryFn: () => api<Session>("/session"),
  staleTime: 5 * 60_000,
});

export const loansQuery = queryOptions({
  queryKey: ["loans"],
  queryFn: () => api<Loans>("/loans"),
});

export const visitQuery = (branch: string) =>
  queryOptions({
    queryKey: ["visit", branch],
    queryFn: () => api<Visit>(`/visit?branch=${encodeURIComponent(branch)}`),
  });
