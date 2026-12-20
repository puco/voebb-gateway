/** Visit area (Visit, Order, Games): queries, writes and the bits of logic the pages share
 * (src/gateway/spa_api_visit.py). */
import { queryOptions, useMutation, useQueryClient } from "@tanstack/react-query";
import { api, post } from "./client";
import type { components } from "./schema";
import type { Job, Loan } from "./types";
import { jobsKey } from "../jobs/JobsProvider";
import { upsertJob } from "../jobs/model";

type S = components["schemas"];
export type Library = S["VisitLibraryOut"];
export type SiteInfo = S["SiteInfoOut"];
export type VisitSites = S["VisitSitesOut"];
export type VisitMore = S["VisitMoreOut"];
export type OrderInfo = S["OrderInfoOut"];
export type OrderPlan = S["OrderPlanOut"];
export type GamesIndex = S["GamesIndexOut"];
export type GameCard = S["GameCardOut"];
export type GameCopy = S["GameCopyOut"];
export type LiveGames = S["LiveGamesOut"];

const qs = (params: Record<string, string | boolean | undefined>) => {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== "" && v !== false) u.set(k, String(v));
  const s = u.toString();
  return s ? "?" + s : "";
};

export const visitSitesQuery = (reader: string) =>
  queryOptions({
    queryKey: ["visit", "", "sites", reader],
    queryFn: () => api<VisitSites>("/visit/sites" + qs({ reader })),
  });

export const visitMoreQuery = (branch: string, reader: string) =>
  queryOptions({
    queryKey: ["visit", branch, "more", reader],
    queryFn: () => api<VisitMore>("/visit/more" + qs({ branch, reader })),
    enabled: !!branch,
  });

export const orderPlanQuery = (itemId: string, account: string, branch: string) =>
  queryOptions({
    queryKey: ["order", itemId, account, branch],
    queryFn: () => api<OrderPlan>("/order" + qs({ item_id: itemId, account, branch })),
    enabled: !!itemId,
    retry: false,
    staleTime: 0, // cached data only, no VÖBB request: always show today's orders
    placeholderData: (prev) => prev,
  });

export const gamesIndexQuery = (p: { platform: string; q: string; branch: string; all: boolean }) =>
  queryOptions({
    queryKey: ["games", "index", p.platform, p.q, p.branch, p.all],
    queryFn: () => api<GamesIndex>("/games/index" + qs(p)),
    placeholderData: (prev) => prev,
  });

export const gamesLiveQuery = (q: string, enabled: boolean) =>
  queryOptions({
    queryKey: ["games", "live", q],
    queryFn: () => api<LiveGames>("/games/live" + qs({ q })),
    enabled: enabled && q.trim().length >= 2,
    staleTime: 10 * 60_000,
    retry: false,
  });

/** A POST that answers 202 with a job: the job goes into the dock at once. */
export function useStartJob<V>(path: string) {
  const qc = useQueryClient();
  return useMutation<Job, Error, V>({
    mutationFn: (v: V) => post<Job>(path, v),
    onSuccess: (job) => qc.setQueryData<Job[]>(jobsKey, (list) => upsertJob(list, job)),
  });
}

// ------------------------------------------------------------- the Return tab

export type TripSort = "shelf" | "title" | "author" | "due" | "card";
export const TRIP_SORTS: TripSort[] = ["shelf", "title", "author", "due", "card"];

/** Natural order of shelf marks like gateway.visit.shelf_key: "1.2 LANG" < "1.10 ABC" <
 * "Mus 400 VIOL"; numbers before words; empty last. */
export function shelfKey(mark: string): string {
  const parts = (mark || "").normalize("NFC").toLowerCase().match(/\d+|[^\d\s.]+/g) ?? [];
  if (!parts.length) return "\u0002";
  return "\u0001" + parts.map((p) => (/^\d+$/.test(p) ? "0" + p.padStart(12, "0") : "1" + p)).join("\u0000");
}

const text = (s: string) => s.toLocaleLowerCase("de").normalize("NFKD");

/** The old trip page's sort orders (viewmodels.TRIP_SORTS). */
export function sortLoans(loans: Loan[], sort: TripSort, cardName: (card: string) => string): Loan[] {
  const due = (l: Loan) => l.due_date ?? "9999";
  const key: Record<TripSort, (l: Loan) => string[]> = {
    shelf: (l) => [shelfKey(l.shelf_mark), text(l.title)],
    title: (l) => [text(l.title)],
    author: (l) => [text(l.author || "~"), text(l.title)],
    due: (l) => [due(l), text(l.title)],
    card: (l) => [text(cardName(l.card)), shelfKey(l.shelf_mark)],
  };
  const k = key[sort];
  return [...loans].sort((a, b) => {
    const x = k(a);
    const y = k(b);
    for (let i = 0; i < x.length; i++) if (x[i] !== y[i]) return x[i] < y[i] ? -1 : 1;
    return 0;
  });
}

/** In the bag, last packed first (the bag lists keys in packing order). */
export function bagged(loans: Loan[], bag: string[]): Loan[] {
  const order = new Map(bag.map((k, i) => [k, i]));
  return loans.filter((l) => order.has(l.key)).sort((a, b) => order.get(b.key)! - order.get(a.key)!);
}

export function osmUrl(lat: number, lon: number): string {
  return `https://www.openstreetmap.org/?mlat=${lat}&mlon=${lon}#map=17/${lat}/${lon}`;
}

// ------------------------------------------------------------------ games

export type PlatformKind = "switch" | "ps" | "xbox" | "other";

/** The console family of a platform code or label (colour of the badge and the tile). */
export function platformKind(codeOrLabel: string): PlatformKind {
  const l = codeOrLabel.toLowerCase();
  if (l.includes("switch") || l.includes("wii") || l.includes("3ds")) return "switch";
  if (l.startsWith("ps") || l.includes("playstation")) return "ps";
  if (l.includes("xbox")) return "xbox";
  return "other";
}

/** Short badge text: "Switch 2", "Switch", "PS5", "Xbox". */
export function platformBadge(label: string): string {
  const l = label.toLowerCase();
  if (l.includes("switch 2")) return "Switch 2";
  if (l.includes("switch")) return "Switch";
  return label
    .replace("Nintendo ", "")
    .replace("PlayStation ", "PS")
    .replace("Xbox Series", "Xbox")
    .replace("Xbox One", "Xbox");
}
