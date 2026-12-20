import { queryOptions } from "@tanstack/react-query";
import { api, qs } from "./client";
import type { Followed, FollowedSeries, Loans, ReturnCheck, Session, Visit, WatchedGames } from "./types";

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
