/** Wishlist and series: queries and writes (gateway.spa_api_wishlist). Jobs (check, look
 * for the book, check VÖBB for a series) go into the dock at once; plain writes update the
 * wishlist optimistically where the row would otherwise sit there for a round trip. */
import { queryOptions, useMutation, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { api, post, qs } from "./client";
import type { components } from "./schema";
import type { Series, WishAdded, Wishlist } from "./types";

type S = components["schemas"];
export type WishPick = S["PickIn"];
export type BulkOut = S["BulkOut"];
export type BookWish = Partial<S["WishBookIn"]> & { reader: string };

export const wishlistKey = ["wishlist"] as const;

export const wishlistFullQuery = queryOptions({
  queryKey: wishlistKey,
  queryFn: () => api<Wishlist>("/wishlist"),
});

/** A series for a reader; ``check`` only after a check_series job filled the cache. */
export const seriesFullQuery = (name: string, author: string, reader: string, check: boolean) =>
  queryOptions({
    queryKey: ["series", name, author, reader, check ? "checked" : ""],
    queryFn: () => api<Series>("/series" + qs({ name, author, reader, check })),
    staleTime: 60_000,
    placeholderData: (prev) => prev,
  });

function afterWishChange(qc: QueryClient) {
  for (const key of ["wishlist", "series", "search", "item", "visit"]) void qc.invalidateQueries({ queryKey: [key] });
}

export function useRemoveWish() {
  const qc = useQueryClient();
  return useMutation<unknown, Error, { item_id: string; reader: string }, Wishlist | undefined>({
    mutationFn: (v) => post("/wishlist/remove", v),
    onMutate: async (v) => {
      await qc.cancelQueries({ queryKey: wishlistKey });
      const before = qc.getQueryData<Wishlist>(wishlistKey);
      qc.setQueryData<Wishlist>(wishlistKey, (old) =>
        old ? { ...old, rows: old.rows.filter((r) => !(r.item_id === v.item_id && r.reader === v.reader)) } : old,
      );
      return before;
    },
    onError: (_e, _v, before) => qc.setQueryData(wishlistKey, before),
    onSettled: () => afterWishChange(qc),
  });
}

/** "Switch to the book": the wish moves to the printed edition (no VÖBB request). */
export function useSwitchEdition() {
  const qc = useQueryClient();
  return useMutation<{ item_id: string }, Error, { item_id: string; reader: string; to: string }, Wishlist | undefined>({
    mutationFn: (v) => post("/wishlist/switch", v),
    onMutate: async (v) => {
      await qc.cancelQueries({ queryKey: wishlistKey });
      const before = qc.getQueryData<Wishlist>(wishlistKey);
      qc.setQueryData<Wishlist>(wishlistKey, (old) =>
        old
          ? {
              ...old,
              rows: old.rows.map((r) =>
                r.item_id === v.item_id && r.reader === v.reader
                  ? { ...r, item_id: v.to, format: null, status: "unchecked" as const, places: [], more: 0 }
                  : r,
              ),
            }
          : old,
      );
      return before;
    },
    onError: (_e, _v, before) => qc.setQueryData(wishlistKey, before),
    onSettled: () => afterWishChange(qc),
  });
}

/** Wish for a record (``item_id``) or, without one, for a book by ISBN / title. */
export function useAddWish() {
  const qc = useQueryClient();
  return useMutation<WishAdded, Error, BookWish & { item_id?: string }>({
    mutationFn: ({ item_id, ...book }) =>
      item_id
        ? post<WishAdded>("/wishlist", {
            item_id,
            reader: book.reader,
            title: book.title,
            author: book.author,
            series: book.series,
            number: book.number,
          })
        : post<WishAdded>("/wishlist/book", book),
    onSettled: () => afterWishChange(qc),
  });
}

/** Several titles at once (Search: records; Discover or a typed list: books). */
export function useBulkWish() {
  const qc = useQueryClient();
  return useMutation<BulkOut, Error, { reader: string; kind: "item" | "book"; do?: "wish" | "read"; picks: WishPick[] }>({
    mutationFn: (v) => post<BulkOut>("/wishlist/bulk", v),
    onSettled: () => afterWishChange(qc),
  });
}

/** One line of a typed list: an ISBN, or "title; author". */
export function parsePick(line: string): WishPick | null {
  const text = line.trim();
  if (!text) return null;
  const digits = text.replace(/[\s-]/g, "");
  if (/^(97[89])?\d{9}[\dXx]$/.test(digits)) return { id: "", isbn: digits.toUpperCase(), title: "", author: "", series: "", no: "" };
  const [title, ...rest] = text.split(";");
  return { id: "", isbn: "", title: title.trim(), author: rest.join(";").trim(), series: "", no: "" };
}
