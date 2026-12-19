/** Household area: Reading, Household (readers), Cards, Libraries, Status - queries,
 * writes and the pure helpers the pages filter and sort with (household.test.ts). */
import { queryOptions, useMutation, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { api, post } from "./client";
import type { components } from "./schema";
import type { Job } from "./types";
import { jobsKey } from "../jobs/JobsProvider";
import { upsertJob } from "../jobs/model";

type S = components["schemas"];
export type Reading = S["ReadingOut"];
export type Mark = S["MarkOut"];
export type Pending = S["PendingOut"];
export type Borrowed = S["BorrowedOut"];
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

export const readingQuery = (reader: string) =>
  queryOptions({
    queryKey: ["reading", reader],
    queryFn: () => api<Reading>("/reading" + qs({ reader })),
  });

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

// ------------------------------------------------------------------ reading

/** Read marks show up as notices elsewhere (item, series, search): refetch those too. */
function afterReading(qc: QueryClient) {
  for (const key of [["reading"], ["item"], ["series"], ["search"]]) void qc.invalidateQueries({ queryKey: key });
}

export function useReadingWrites(reader: string) {
  const qc = useQueryClient();
  const key = readingQuery(reader).queryKey;
  const optimistic = (change: (r: Reading) => Reading) => async () => {
    await qc.cancelQueries({ queryKey: key });
    const before = qc.getQueryData<Reading>(key);
    if (before) qc.setQueryData<Reading>(key, change(before));
    return before;
  };
  const restore = (_e: unknown, _v: unknown, before: Reading | undefined) => {
    if (before) qc.setQueryData(key, before);
  };
  type Ctx = Reading | undefined;
  type Answer = { card: string; key: string; reader: string };
  const unmark = useMutation<unknown, Error, Mark, Ctx>({
    mutationFn: (m) => post("/reading/unmark", { reader, key: m.key }),
    onMutate: (m) => optimistic((r) => ({ ...r, marks: r.marks.filter((x) => x.key !== m.key) }))(),
    onError: restore,
    onSettled: () => afterReading(qc),
  });
  const date = useMutation<Mark, Error, { key: string; read_on: string }>({
    mutationFn: (v) => post<Mark>("/reading/date", { reader, ...v }),
    onSuccess: (mark) => {
      qc.setQueryData<Reading>(key, (r) =>
        r ? { ...r, marks: sortMarks(r.marks.map((m) => (m.key === mark.key ? mark : m))) } : r,
      );
    },
  });
  const answer = useMutation<unknown, Error, Answer, Ctx>({
    mutationFn: (v) => post("/reading/returned", v),
    onMutate: (v) =>
      optimistic((r) => ({ ...r, pending: r.pending.filter((p) => !(p.card === v.card && p.key === v.key)) }))(),
    onError: restore,
    onSettled: () => afterReading(qc),
  });
  const skipAll = useMutation<unknown, Error, void, Ctx>({
    mutationFn: () => post("/reading/returned/skip-all"),
    onMutate: optimistic((r) => ({ ...r, pending: [] })),
    onError: restore,
    onSettled: () => afterReading(qc),
  });
  return { unmark, date, answer, skipAll };
}

/** Newest read first (a month or year counts as its start), undated last; ties: last
 * marked first - like the web page (web._read_sort). */
export function sortMarks(marks: Mark[]): Mark[] {
  return [...marks].sort(
    (a, b) => (b.read_on || "").localeCompare(a.read_on || "") || (b.marked_at ?? 0) - (a.marked_at ?? 0),
  );
}

/** "Who read it?" buttons: the card's readers first; the rest go into "someone else". */
export function whoButtons(p: Pending, everyone: string[], fallback: string): { first: string[]; others: string[] } {
  const first = p.readers.length ? p.readers : fallback ? [fallback] : [];
  return { first, others: everyone.filter((id) => !first.includes(id)) };
}

/** Link of a read or borrowed book: the catalogue record, else the book page. */
export function bookHref(b: { item_id: string; isbn: string; title: string; author: string }): string {
  if (b.item_id) return `/app/item/${encodeURIComponent(b.item_id)}`;
  const u = new URLSearchParams(Object.entries({ isbn: b.isbn, title: b.title, author: b.author }).filter(([, v]) => v));
  return "/app/book?" + u.toString();
}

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
