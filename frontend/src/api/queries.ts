import { queryOptions } from "@tanstack/react-query";
import { api } from "./client";
import type {
  Followed,
  FollowedSeries,
  Games,
  Item,
  Loans,
  ReturnCheck,
  SearchResult,
  Series,
  Session,
  Visit,
  WatchedGames,
  Wishlist,
} from "./types";

const qs = (params: Record<string, string | number | boolean | undefined>) => {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== "" && v !== false) u.set(k, String(v));
  const s = u.toString();
  return s ? "?" + s : "";
};

export const sessionQuery = queryOptions({
  queryKey: ["session"],
  queryFn: () => api<Session>("/session"),
  staleTime: 5 * 60_000,
});

export const loansQuery = queryOptions({
  queryKey: ["loans"],
  queryFn: () => api<Loans>("/loans"),
});

export const visitQuery = (branch: string, reader = "") =>
  queryOptions({
    queryKey: ["visit", branch, reader],
    queryFn: () => api<Visit>("/visit" + qs({ branch, reader })),
  });

export const wishlistQuery = queryOptions({
  queryKey: ["wishlist"],
  queryFn: () => api<Wishlist>("/wishlist"),
});

export const searchQuery = (q: string, format: string, pages: number) =>
  queryOptions({
    queryKey: ["search", q, format, pages],
    queryFn: () => api<SearchResult>("/search" + qs({ q, format, pages })),
    enabled: q.trim().length >= 2,
    staleTime: 5 * 60_000,
    placeholderData: (prev) => prev,
  });

export const itemQuery = (id: string, reader: string) =>
  queryOptions({
    queryKey: ["item", id, reader],
    queryFn: () => api<Item>(`/item/${encodeURIComponent(id)}` + qs({ reader })),
    staleTime: 60_000,
  });

export const seriesQuery = (name: string, author: string, reader: string) =>
  queryOptions({
    queryKey: ["series", name, author, reader],
    queryFn: () => api<Series>("/series" + qs({ name, author, reader })),
    staleTime: 60_000,
  });

export const followedQuery = (reader: string) =>
  queryOptions({
    queryKey: ["series", "followed", reader],
    queryFn: () => api<Followed>("/series/followed" + qs({ reader })),
  });

export const followedDetailQuery = (key: string, reader: string) =>
  queryOptions({
    queryKey: ["series", "followed", reader, key],
    queryFn: () => api<FollowedSeries>(`/series/followed/${encodeURIComponent(key)}` + qs({ reader })),
  });

export const gamesQuery = (platform: string, q: string, all: boolean) =>
  queryOptions({
    queryKey: ["games", platform, q, all],
    queryFn: () => api<Games>("/games" + qs({ platform, q, all })),
    placeholderData: (prev) => prev,
  });

export const watchedGamesQuery = (reader: string) =>
  queryOptions({
    queryKey: ["games", "watch", reader],
    queryFn: () => api<WatchedGames>("/games/watch" + qs({ reader })),
  });

export const returnCheckQuery = (branch: string) =>
  queryOptions({
    queryKey: ["visit", branch, "return-check"],
    queryFn: () => api<ReturnCheck>("/visit/return-check" + qs({ branch })),
    enabled: !!branch,
  });
