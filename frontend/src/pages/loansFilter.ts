/** Loans page filters, sort and groups - the web app's dashboard (web.py `dashboard`):
 * card / due (overdue, this week, in the bag) / branch / media filters, sorted by due date
 * (grouped overdue / this week / later), title or author (one group). Pure: loansFilter.test.ts. */
import type { Loan } from "../api/types";

export type LoanSort = "due" | "title" | "author";
export type DueFilter = "" | "overdue" | "week" | "bag";
export type LoanFilters = { card: string; due: DueFilter; branch: string; media: string; sort: LoanSort };
export type LoanGroup = { key: "" | "overdue" | "week" | "later"; loans: Loan[] };

export const NO_FILTERS: LoanFilters = { card: "", due: "", branch: "", media: "", sort: "due" };
export const SORTS: LoanSort[] = ["due", "title", "author"];

/** Like gateway.visit.text_key: case-folded, empty and one-letter placeholders last. */
function textKey(text: string): [number, string] {
  const folded = (text ?? "").normalize("NFC").toLocaleLowerCase().trim();
  return [folded.length < 2 ? 1 : 0, folded];
}

function cmpText(a: string, b: string): number {
  const [ea, ta] = textKey(a);
  const [eb, tb] = textKey(b);
  return ea - eb || (ta < tb ? -1 : ta > tb ? 1 : 0);
}

function cmpDue(a: Loan, b: Loan): number {
  const da = a.due_date ?? "9999-12-31";
  const db = b.due_date ?? "9999-12-31";
  return da < db ? -1 : da > db ? 1 : 0;
}

export function sortLoans(loans: Loan[], sort: LoanSort): Loan[] {
  const out = [...loans];
  if (sort === "title") out.sort((a, b) => cmpText(a.title, b.title) || cmpDue(a, b));
  else if (sort === "author") out.sort((a, b) => cmpText(a.author, b.author) || cmpText(a.title, b.title));
  else out.sort((a, b) => cmpDue(a, b) || cmpText(a.title, b.title));
  return out;
}

export function filterLoans(loans: Loan[], f: LoanFilters): Loan[] {
  return loans.filter(
    (l) =>
      (!f.card || l.card === f.card) &&
      (!f.branch || l.library === f.branch) &&
      (!f.media || l.media_type === f.media) &&
      (!f.due || (f.due === "bag" ? !!l.in_bag : l.due_group === f.due)),
  );
}

/** Sorted by due date: overdue / this week / later (empty ones left out); else one group. */
export function groupLoans(loans: Loan[], sort: LoanSort): LoanGroup[] {
  const sorted = sortLoans(loans, sort);
  if (sort !== "due") return sorted.length ? [{ key: "", loans: sorted }] : [];
  return (["overdue", "week", "later"] as const)
    .map((key) => ({ key, loans: sorted.filter((l) => l.due_group === key) }))
    .filter((g) => g.loans.length);
}

export function countLoans(loans: Loan[]): { overdue: number; week: number; bag: number } {
  return {
    overdue: loans.filter((l) => l.due_group === "overdue").length,
    week: loans.filter((l) => l.due_group === "week").length,
    bag: loans.filter((l) => !!l.in_bag).length,
  };
}

const distinct = (xs: string[]) => [...new Set(xs.filter(Boolean))].sort((a, b) => a.localeCompare(b));
export const branchesOf = (loans: Loan[]) => distinct(loans.map((l) => l.library));
export const mediaTypesOf = (loans: Loan[]) => distinct(loans.map((l) => l.media_type));

/** Filters from the URL (?card=&due=&branch=&media=), the sort remembered per device. */
export function parseFilters(s: Record<string, unknown>, sort: string | null): LoanFilters {
  const str = (v: unknown) => (typeof v === "string" ? v : "");
  const due = str(s.due);
  return {
    card: str(s.card),
    due: due === "overdue" || due === "week" || due === "bag" ? due : "",
    branch: str(s.branch),
    media: str(s.media),
    sort: SORTS.includes(sort as LoanSort) ? (sort as LoanSort) : "due",
  };
}

/** "due" tone of a loan like the web app's due_class: overdue bad, within 3 days warn. */
export function dueTone(loan: Pick<Loan, "days_left">): "" | "bad" | "warn" {
  const d = loan.days_left;
  if (d === null || d === undefined) return "";
  return d < 0 ? "bad" : d <= 3 ? "warn" : "";
}

/** "19.12." like the web app's ddmm. */
export function ddmm(iso: string | null | undefined): string {
  if (!iso) return "?";
  const [, m, d] = iso.split("-");
  return `${d}.${m}.`;
}

/** The web app's media_name: console, game, film, audio, ebook or book. */
export type MediaKind = "console" | "game" | "film" | "audio" | "ebook" | "book";
export function mediaKind(media: string): MediaKind {
  const m = (media ?? "").toLowerCase();
  if (m.includes("konsole") || (m.includes("video") && m.includes("spiel"))) return "console";
  if (m.includes("spiel") && !m.includes("hörspiel")) return "game";
  if (m.includes("dvd") || m.includes("blu") || m.includes("film")) return "film";
  if (m.includes("cd") || m.includes("hör") || m.includes("audio") || m.includes("mp3")) return "audio";
  if (m.includes("onleihe") || m.includes("e-book") || m.includes("ebook")) return "ebook";
  return "book";
}
export const MEDIA_ICONS: Record<MediaKind, string> = {
  console: "gamepad-2",
  game: "dices",
  film: "film",
  audio: "headphones",
  ebook: "tablet",
  book: "book-open",
};

function crc32(text: string): number {
  let c = ~0;
  for (const byte of new TextEncoder().encode(text)) {
    c ^= byte;
    for (let k = 0; k < 8; k++) c = c & 1 ? (c >>> 1) ^ 0xedb88320 : c >>> 1;
  }
  return ~c >>> 0;
}

/** Cloth colour of a book without a cover - the same as the web app's (zlib.crc32). */
const JACKETS = ["#3d5a80", "#7a4b94", "#2f6f5e", "#9a4a2f", "#5b544a", "#2e5e8c", "#8a3b55"];
export function jacketColor(title: string): string {
  return JACKETS[crc32((title ?? "").normalize("NFC").toLocaleLowerCase()) % JACKETS.length];
}
