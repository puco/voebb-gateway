/** Find area: the parts with branches (URL params, availability tone, selection, copies,
 * distances), kept pure for the tests. */
import type { BookCard, BranchRef, FindCopy, FindHit, Pick, Where } from "../api/find";

export type View = "list" | "cards";
export type SearchParams = { q?: string; format?: string; shelf?: boolean; view?: View; pages?: number };

/** A search param as text: the router reads "9783…" (an ISBN) as a number. */
export function text(v: unknown): string | undefined {
  if (typeof v === "number" && Number.isFinite(v)) return String(v);
  return typeof v === "string" && v.trim() ? v : undefined;
}

export function validateSearchSearch(s: Record<string, unknown>): SearchParams {
  const pages = Number(s.pages);
  return {
    q: text(s.q),
    format: typeof s.format === "string" && /^[a-z_]+$/.test(s.format) ? s.format : undefined,
    shelf: s.shelf === true || s.shelf === "1" || s.shelf === 1 ? true : undefined,
    view: s.view === "cards" || s.view === "list" ? s.view : undefined,
    pages: Number.isInteger(pages) && pages > 1 ? Math.min(pages, 10) : undefined,
  };
}

export type BookParams = { isbn?: string; title?: string; author?: string };

export function validateBookSearch(s: Record<string, unknown>): BookParams {
  return { isbn: text(s.isbn), title: text(s.title), author: text(s.author) };
}

export type DiscoverParams = { q?: string; author?: string; subject?: string; similar?: string; language?: string };

export function validateDiscoverSearch(s: Record<string, unknown>): DiscoverParams {
  return { q: text(s.q), author: text(s.author), subject: text(s.subject), similar: text(s.similar), language: text(s.language) };
}

/** '800 m', '1.5 km' ('1,5 km' in German and Slovak), '12 km' - like the web app. */
export function kmText(km: number | null | undefined, lang: string): string {
  if (km === null || km === undefined) return "";
  const text = km < 1 ? `${Math.round(km * 1000)} m` : km < 10 ? `${km.toFixed(1)} km` : `${Math.round(km)} km`;
  return lang === "de" || lang === "sk" ? text.replace(".", ",") : text;
}

/** A branch as shown everywhere: ★ for the reader's own, else the distance. */
export function branchLabel(b: BranchRef, lang: string): string {
  if (b.mine) return `★ ${b.short}`;
  const d = kmText(b.km, lang);
  return d ? `${b.short} · ${d}` : b.short;
}

export type Tone = "ok" | "warn" | "bad" | "muted";

/** Green at the reader's libraries (or anywhere when they have none set), orange only
 * elsewhere, red nowhere; without an item page VÖBB's own available flag decides. */
export function whereTone(where: Where | null | undefined, available: boolean | null | undefined): Tone {
  if (where) {
    if (where.mine.length || (where.any && !where.known)) return "ok";
    return where.any ? "warn" : "bad";
  }
  return available ? "ok" : available === false ? "bad" : "muted";
}

export function hitPick(h: FindHit): Pick {
  return { id: h.item_id, isbn: h.isbn, title: h.full_title, author: h.author, series: h.series, no: h.number ? String(h.number) : "" };
}

export function bookPick(b: BookCard): Pick {
  return { id: "", isbn: b.isbn, title: b.title, author: b.authors[0] ?? "", series: b.series, no: b.series_number };
}

export const pickKey = (p: Pick): string => p.id || p.isbn || `${p.title}|${p.author}`;

export function toggled(set: Set<string>, key: string): Set<string> {
  const next = new Set(set);
  if (next.has(key)) next.delete(key);
  else next.add(key);
  return next;
}

/** "Select all": all when not every one is ticked yet, else none. */
export function allOrNone(keys: string[], picked: Set<string>): Set<string> {
  return keys.length && keys.every((k) => picked.has(k)) ? new Set() : new Set(keys);
}

/** Item copies: the reader's libraries only (when they have any), or all by distance. */
export function copiesShown(copies: FindCopy[], showAll: boolean, preferred: string[]): FindCopy[] {
  if (showAll || !preferred.length) return copies;
  return copies.filter((c) => c.mine);
}

/** Search hits that can be ticked: records (not whole series). */
export const pickable = (h: FindHit): boolean => !!h.item_id && !h.series_record;
