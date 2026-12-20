/** Read marks and "who read it?" (src/gateway/spa_api_reading.py, docs/SPA_API.md "Reading
 * and read marks"): the Reading page's query and every ✓ Read of the app - Loans, Search,
 * item, book, Discover, ticked results - write through the same routes. After any write
 * everything that shows a mark refetches (afterReadMark), so the pages agree. */
import { queryOptions, useMutation, useQueryClient, type QueryClient, type QueryKey } from "@tanstack/react-query";
import { api, post } from "./client";
import { loanExtrasQuery, type LoanExtras } from "./loans";
import type { components } from "./schema";

type S = components["schemas"];
export type Reading = S["ReadingOut"];
export type Mark = S["MarkOut"];
export type Pending = S["PendingOut"];
export type Borrowed = S["BorrowedOut"];
export type ReadMarkOut = S["ReadMarkOut"];

export const readingQuery = (reader: string) =>
  queryOptions({
    queryKey: ["reading", reader],
    queryFn: () => api<Reading>("/reading" + (reader ? "?" + new URLSearchParams({ reader }).toString() : "")),
  });

// ------------------------------------------------------------------- routes

/** A book to mark: the record, the ISBN or the title (the rest may be left out). */
export type ReadBook = Partial<S["ReadBookIn"]>;
type Who = { reader: string };

export const markRead = (body: Who & ReadBook) => post<ReadMarkOut>("/reading/mark", body);
export const markManyRead = (body: Who & { books: ReadBook[] }) => post<S["ReadMarksOut"]>("/reading/mark-many", body);
export const unmarkRead = (body: Who & { key: string }) => post<S["UnmarkOut"]>("/reading/unmark", body);
/** read_on: YYYY-MM-DD, YYYY-MM, YYYY or 12.3.2026 (the web app's parser); "" clears. */
export const setReadDate = (body: Who & { key: string; read_on: string }) => post<Mark>("/reading/date", body);
/** reader "" = nobody read it. */
export const answerReturned = (body: { card: string; key: string; reader: string }) => post<S["ReturnedAnswerOut"]>("/reading/returned", body);
export const skipAllReturned = () => post<S["SkippedOut"]>("/reading/returned/skip-all");

/** Every view that shows read marks or returned loans: the Loans ✓ and "who read it?",
 * Reading, item and book pages ("item" covers ["item", "book", …]), Search and Discover
 * hits, Series volumes and the Wishlist's read notices. */
export const READ_VIEWS: QueryKey[] = [loanExtrasQuery.queryKey, ["reading"], ["item"], ["search"], ["discover"], ["series"], ["wishlist"]];

export function afterReadMark(qc: QueryClient): void {
  for (const queryKey of READ_VIEWS) void qc.invalidateQueries({ queryKey });
}

// ---------------------------------------------------------- pure helpers

/** The Loans extras with `reader`'s mark on one loan set ("" removes it). */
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

type ReturnedRef = { card: string; key: string };
const same = (a: ReturnedRef) => (b: ReturnedRef) => a.card === b.card && a.key === b.key;

/** Loans and Reading list the same returned loans: drop answered ones from both. */
export function withoutReturned(extras: LoanExtras, gone: (r: ReturnedRef) => boolean): LoanExtras {
  return { ...extras, returned: extras.returned.filter((r) => !gone(r)) };
}

export function readingWithout(reading: Reading, gone: (r: ReturnedRef) => boolean): Reading {
  return { ...reading, pending: reading.pending.filter((p) => !gone(p)) };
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

// ------------------------------------------------------------------- hooks

type Snapshot = { extras: LoanExtras | undefined; reading: [QueryKey, Reading | undefined][] };

/** Optimistic: answered returned loans leave Loans and Reading at once; a refusal puts
 * them back. */
async function dropReturned(qc: QueryClient, gone: (r: ReturnedRef) => boolean): Promise<Snapshot> {
  await Promise.all([qc.cancelQueries({ queryKey: loanExtrasQuery.queryKey }), qc.cancelQueries({ queryKey: ["reading"] })]);
  const before: Snapshot = {
    extras: qc.getQueryData<LoanExtras>(loanExtrasQuery.queryKey),
    reading: qc.getQueriesData<Reading>({ queryKey: ["reading"] }),
  };
  qc.setQueryData<LoanExtras>(loanExtrasQuery.queryKey, (old) => (old ? withoutReturned(old, gone) : old));
  qc.setQueriesData<Reading>({ queryKey: ["reading"] }, (old) => (old ? readingWithout(old, gone) : old));
  return before;
}

function restore(qc: QueryClient, before: Snapshot | undefined) {
  if (!before) return;
  qc.setQueryData(loanExtrasQuery.queryKey, before.extras);
  for (const [key, data] of before.reading) qc.setQueryData(key, data);
}

/** "Who read it?" for a returned loan: a reader, or "" for nobody (Loans and Reading). */
export function useReturnedAnswer() {
  const qc = useQueryClient();
  return useMutation<S["ReturnedAnswerOut"], Error, { card: string; key: string; reader: string }, Snapshot>({
    mutationFn: answerReturned,
    onMutate: (v) => dropReturned(qc, same(v)),
    onError: (_e, _v, before) => restore(qc, before),
    onSettled: () => afterReadMark(qc),
  });
}

/** "Dismiss all": nobody read any of the waiting returned loans. */
export function useSkipAllReturned() {
  const qc = useQueryClient();
  return useMutation<S["SkippedOut"], Error, void, Snapshot>({
    mutationFn: skipAllReturned,
    onMutate: () => dropReturned(qc, () => true),
    onError: (_e, _v, before) => restore(qc, before),
    onSettled: () => afterReadMark(qc),
  });
}

export type LoanReadVars = { card: string; key: string; reader: string; isbn: string; title: string; author: string; undo: string };

/** The Loans ✓ Read for a reader, optimistic: the mark shows at once ("…" until the key
 * comes back), a refusal takes it back. */
export function useLoanReadMark() {
  const qc = useQueryClient();
  const key = loanExtrasQuery.queryKey;
  return useMutation<unknown, Error, LoanReadVars, LoanExtras | undefined>({
    mutationFn: (v) =>
      v.undo
        ? unmarkRead({ reader: v.reader, key: v.undo })
        : markRead({ reader: v.reader, isbn: v.isbn, title: v.title, author: v.author }),
    onMutate: async (v) => {
      await qc.cancelQueries({ queryKey: key });
      const before = qc.getQueryData<LoanExtras>(key);
      qc.setQueryData<LoanExtras>(key, (old) => (old ? setMark(old, v.card, v.key, v.reader, v.undo ? "" : "…") : old));
      return before;
    },
    onError: (_e, _v, before) => qc.setQueryData(key, before),
    onSettled: () => afterReadMark(qc),
  });
}

/** The Reading page's writes for `reader`: remove a mark (optimistic) and date it. */
export function useReadingWrites(reader: string) {
  const qc = useQueryClient();
  const key = readingQuery(reader).queryKey;
  const unmark = useMutation<unknown, Error, Mark, Reading | undefined>({
    mutationFn: (m) => unmarkRead({ reader, key: m.key }),
    onMutate: async (m) => {
      await qc.cancelQueries({ queryKey: key });
      const before = qc.getQueryData<Reading>(key);
      if (before) qc.setQueryData<Reading>(key, { ...before, marks: before.marks.filter((x) => x.key !== m.key) });
      return before;
    },
    onError: (_e, _m, before) => {
      if (before) qc.setQueryData(key, before);
    },
    onSettled: () => afterReadMark(qc),
  });
  const date = useMutation<Mark, Error, { key: string; read_on: string }>({
    mutationFn: (v) => setReadDate({ reader, ...v }),
    onSuccess: (mark) => {
      qc.setQueryData<Reading>(key, (r) => (r ? { ...r, marks: sortMarks(r.marks.map((m) => (m.key === mark.key ? mark : m))) } : r));
      afterReadMark(qc);
    },
  });
  return { unmark, date, answer: useReturnedAnswer(), skipAll: useSkipAllReturned() };
}
