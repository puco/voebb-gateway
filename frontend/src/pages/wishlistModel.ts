/** Wishlist page logic without React: filters, counts, sort orders, grouping by reader,
 * the check's state line (like the old page's "Check now" sheet). */
import type { Job, Reader, Wish } from "../api/types";

export type StatusFilter = "" | "shelf" | "magazin" | "lent";
export type WishSort = "added" | "title" | "status" | "checked";
export const WISH_SORTS: WishSort[] = ["added", "title", "status", "checked"];

/** Same groups as the server's WISH_FILTERS: "lent" also covers "on a shelf elsewhere". */
export const STATUS_FILTERS: Record<Exclude<StatusFilter, "">, Wish["status"][]> = {
  shelf: ["shelf"],
  magazin: ["magazin"],
  lent: ["lent", "nothere"],
};

export function byReader(rows: Wish[], reader: string): Wish[] {
  return reader ? rows.filter((r) => r.reader === reader) : rows;
}

export function byStatus(rows: Wish[], filter: StatusFilter): Wish[] {
  return filter ? rows.filter((r) => STATUS_FILTERS[filter].includes(r.status)) : rows;
}

export function statusCounts(rows: Wish[]): Record<Exclude<StatusFilter, "">, number> {
  const count = (f: Exclude<StatusFilter, "">) => rows.filter((r) => STATUS_FILTERS[f].includes(r.status)).length;
  return { shelf: count("shelf"), magazin: count("magazin"), lent: count("lent") };
}

const STATUS_RANK: Record<Wish["status"], number> = {
  shelf: 0,
  magazin: 1,
  nothere: 2,
  lent: 3,
  unchecked: 4,
  pending: 5,
};

/** "added" keeps the server's order (as added; a series together in volume order). */
export function sortWishes(rows: Wish[], sort: WishSort, locale = "de"): Wish[] {
  if (sort === "added") return rows;
  const out = [...rows];
  const collator = new Intl.Collator(locale, { sensitivity: "base", numeric: true });
  if (sort === "title") out.sort((a, b) => collator.compare(a.title, b.title));
  if (sort === "status")
    out.sort((a, b) => STATUS_RANK[a.status] - STATUS_RANK[b.status] || (a.back ?? "").localeCompare(b.back ?? ""));
  if (sort === "checked") out.sort((a, b) => (a.checked_at ?? 0) - (b.checked_at ?? 0)); // longest ago first
  return out;
}

/** Rows per reader in the household's order; readers without rows are left out. */
export function groupByReader(readers: Reader[], rows: Wish[]): [Reader, Wish[]][] {
  const known = new Set(readers.map((r) => r.id));
  const groups: [Reader, Wish[]][] = readers.map((r) => [r, rows.filter((w) => w.reader === r.id)]);
  const others = rows.filter((w) => !known.has(w.reader)); // a reader no longer configured
  if (others.length) groups.push([{ id: "", name: "?", cards: [], linked: false }, others]);
  return groups.filter(([, list]) => list.length);
}

/** The check's job key, like the server's wish_check_key. */
export function checkKey(reader: string): string {
  return "wishlist:" + (reader || "all");
}

export type CheckLimit = "" | "budget" | "paused" | "batch";

/** What the finished check said: new on the shelf, why it stopped early, errors. */
export function checkResult(job: Job): { wanted: number; fresh: number; errors: number; limited: CheckLimit } {
  const r = job.result ?? {};
  const n = (v: unknown) => (typeof v === "number" ? v : 0);
  const limited = typeof r.limited === "string" && ["budget", "paused", "batch"].includes(r.limited) ? (r.limited as CheckLimit) : "";
  return { wanted: n(r.wanted), fresh: n(r.new), errors: n(r.errors), limited };
}

/** A finished check is shown this long (the server keeps it as long: JobRunner.KEEP). */
export const CHECK_SHOWN_SECONDS = 3600;

export function recentlyFinished(job: Job | undefined, now = Date.now() / 1000): boolean {
  return !!job?.finished_at && now - job.finished_at < CHECK_SHOWN_SECONDS;
}
