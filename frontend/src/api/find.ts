/** Find area (Search, item, book, Discover): queries and writes (gateway/spa_api_find.py).
 * Query keys: ["search", …], ["item", id, …], ["item", "book", …] (the book page sits under
 * "item" so WishHeart's invalidation reaches it), ["discover", …]. */
import { queryOptions, type QueryClient } from "@tanstack/react-query";
import { api, post } from "./client";
import type { components } from "./schema";

type S = components["schemas"];
export type FindHit = S["HitOut"];
export type FindSearch = S["SearchOut"];
export type FindItem = S["ItemOut"];
export type FindCopy = S["ItemCopyOut"];
export type FindOption = S["OptionOut"];
export type Where = S["WhereOut"];
export type BranchRef = S["BranchOut"];
export type ReadHit = S["FindReadOut"];
export type BookPage = S["BookOut"];
export type BookVersion = S["VersionOut"];
export type BookCard = S["BookCardOut"];
export type Discover = S["DiscoverOut"];
export type FollowedAuthor = S["FollowedAuthorOut"];
export type Pick = S["FindPickIn"];
export type BulkOut = S["FindBulkOut"];
export type WishAdded = S["WishAddedOut"];
export type ReadDateOut = S["ReadDateOut"];

const qs = (params: Record<string, string | number | boolean | undefined>) => {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== "" && v !== false) u.set(k, String(v));
  const s = u.toString();
  return s ? "?" + s : "";
};

export type SearchArgs = { q: string; format: string; shelf: boolean; pages: number; reader: string };

export const findSearchQuery = (a: SearchArgs) =>
  queryOptions({
    queryKey: ["search", a.q, a.format, a.shelf, a.pages, a.reader],
    queryFn: () => api<FindSearch>("/search" + qs({ ...a, pages: a.pages > 1 ? a.pages : undefined })),
    enabled: a.q.trim().length >= 2,
    staleTime: 5 * 60_000,
  });

export const findItemQuery = (id: string, reader: string, card = "") =>
  queryOptions({
    queryKey: ["item", id, reader, card],
    queryFn: () => api<FindItem>(`/item/${encodeURIComponent(id)}` + qs({ reader, card })),
    staleTime: 60_000,
  });

export type BookArgs = { isbn: string; title: string; author: string };

export const bookQuery = (b: BookArgs, reader: string) =>
  queryOptions({
    queryKey: ["item", "book", b.isbn, b.title, b.author, reader],
    queryFn: () => api<BookPage>("/book" + qs({ ...b, reader })),
    enabled: !!(b.isbn || b.title),
    staleTime: 5 * 60_000,
  });

export type DiscoverArgs = { q: string; author: string; subject: string; similar: string; language: string };

export const discoverQuery = (d: DiscoverArgs, reader: string) =>
  queryOptions({
    queryKey: ["discover", d.q, d.author, d.subject, d.similar, d.language, reader],
    queryFn: () => api<Discover>("/discover" + qs({ ...d, reader })),
    staleTime: 5 * 60_000,
    placeholderData: (prev) => prev,
  });

/** Everything a read mark, a wish or a follow can change in this area. */
export function refetchFind(qc: QueryClient, also: string[] = []): void {
  for (const key of ["search", "item", "discover", ...also]) void qc.invalidateQueries({ queryKey: [key] });
}

export const markRead = (body: { reader: string; item_id?: string; isbn?: string; title?: string; author?: string; undo?: string }) =>
  post<{ marked: string }>("/read", body);

export const setReadDate = (body: { reader: string; key: string; read_on: string }) =>
  post<ReadDateOut>("/read/date", body);

export const wishBook = (body: { reader: string; isbn: string; title: string; author: string }) =>
  post<WishAdded>("/book/wish", body);

export const bulk = (body: { reader: string; kind: "item" | "book"; do: "wish" | "read"; picks: Pick[] }) =>
  post<BulkOut>("/find/bulk", body);

export const followAuthor = (reader: string, name: string) => post<FollowedAuthor>("/authors", { reader, name });

export const unfollowAuthor = (reader: string, name: string) =>
  post<{ removed: boolean }>("/authors/remove", { reader, name });
