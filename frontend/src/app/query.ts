import { QueryClient } from "@tanstack/react-query";
import type { PersistedClient, Persister } from "@tanstack/react-query-persist-client";
import { del, get, set } from "idb-keyval";
import { ApiError } from "../api/client";

/** Cached data first: everything shown before is shown again at once (IndexedDB), then
 * refetched. Queued writes (bag ticks offline) survive a reload - see mutations.ts. */
export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 15_000,
      gcTime: 24 * 60 * 60_000,
      retry: (count, err) => !(err instanceof ApiError && err.status < 500) && count < 2,
      refetchOnWindowFocus: true,
    },
    mutations: { networkMode: "offlineFirst" },
  },
});

export const persister: Persister = {
  persistClient: (client: PersistedClient) => set("voebb-query", client),
  restoreClient: () => get<PersistedClient>("voebb-query"),
  removeClient: () => del("voebb-query"),
};

// bump when cached shapes change incompatibly
export const CACHE_BUSTER = "1";
