/** Household area: Household (readers), Cards, Libraries, Status - queries, writes and
 * the pure helpers the pages filter and sort with (household.test.ts). Reading: reading.ts. */
import { queryOptions, useMutation, useQueryClient } from "@tanstack/react-query";
import { api, post } from "./client";
import type { components } from "./schema";
import type { Job } from "./types";
import { jobsKey } from "../jobs/JobsProvider";
import { upsertJob } from "../jobs/model";

type S = components["schemas"];
export type Household = S["HouseholdOut"];
export type HouseholdReader = S["HouseholdReaderOut"];
export type CardsStatus = S["CardsOut"];
export type CardStatus = S["CardStatusOut"];
export type Libraries = S["LibrariesOut"];
export type Library = S["LibraryOut"];
export type DayHours = S["DayHoursOut"];
export type Status = S["StatusOut"];

const qs = (params: Record<string, string>) => {
  const u = new URLSearchParams(Object.entries(params).filter(([, v]) => v));
  const s = u.toString();
  return s ? "?" + s : "";
};

export const householdQuery = queryOptions({
  queryKey: ["readers"],
  queryFn: () => api<Household>("/readers"),
});

export const cardsQuery = queryOptions({
  queryKey: ["cards"],
  queryFn: () => api<CardsStatus>("/cards"),
});

export const librariesQuery = (reader: string) =>
  queryOptions({
    queryKey: ["libraries", reader],
    queryFn: () => api<Libraries>("/libraries" + qs({ reader })),
    staleTime: 60_000,
  });

export const statusQuery = queryOptions({
  queryKey: ["status"],
  queryFn: () => api<Status>("/status"),
  refetchInterval: 60_000,
});

// ---------------------------------------------------------------- household

export type ReaderAction =
  | { do: "add"; name: string; cards: string[] }
  | { do: "save"; reader: string; name: string; cards: string[] }
  | { do: "me" | "unlink" | "delete"; reader: string };

export function useHouseholdWrite() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (a: ReaderAction) => {
      if (a.do === "add") return post<Household>("/readers", { name: a.name, cards: a.cards });
      const path = `/readers/${encodeURIComponent(a.reader)}`;
      if (a.do === "save") return post<Household>(path, { name: a.name, cards: a.cards });
      return post<Household>(`${path}/${a.do}`);
    },
    onSuccess: (data) => {
      qc.setQueryData(householdQuery.queryKey, data);
      for (const key of [["session"], ["reading"], ["libraries"], ["wishlist"]]) void qc.invalidateQueries({ queryKey: key });
    },
  });
}

/** Cards ticked in the edit form, in the household's card order (the first sets the
 * libraries and alerts, like the web form). */
export function toggleCard(all: string[], picked: string[], card: string): string[] {
  const next = picked.includes(card) ? picked.filter((c) => c !== card) : [...picked, card];
  return all.filter((c) => next.includes(c));
}

// -------------------------------------------------------------------- cards

export function useStartJob(path: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body?: unknown) => post<Job>(path, body),
    onSuccess: (job: Job) => qc.setQueryData<Job[]>(jobsKey, (list) => upsertJob(list, job)),
  });
}

// ---------------------------------------------------------------- libraries

export type LibFilter = { open: boolean; mine: boolean };

export function filterLibraries(rows: Library[], f: LibFilter): Library[] {
  return rows.filter((r) => (!f.open || r.open_now) && (!f.mine || r.fav));
}

/** The library the week panel starts with: the first of the reader's, else the first. */
export function firstSelected(rows: Library[]): Library | undefined {
  return rows.find((r) => r.fav) ?? rows[0];
}

/** "08–22" for week tiles (the web page drops ":00"). */
export function shortHours(text: string): string {
  return text.replace(/:00/g, "");
}

// ------------------------------------------------------------------- status

export function leftTone(s: Pick<Status, "remaining" | "budget">): "bad" | "warn" | "ok" {
  return s.remaining <= 0 ? "bad" : s.remaining < s.budget * 0.15 ? "warn" : "ok";
}

export const pct = (n: number, of: number) => (of ? Math.round((1000 * n) / of) / 10 : 0);
