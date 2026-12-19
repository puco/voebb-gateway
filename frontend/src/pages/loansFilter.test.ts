import type { Loan } from "../api/types";
import {
  branchesOf,
  countLoans,
  ddmm,
  dueTone,
  filterLoans,
  groupLoans,
  mediaTypesOf,
  NO_FILTERS,
  parseFilters,
  sortLoans,
} from "./loansFilter";

function loan(over: Partial<Loan>): Loan {
  return {
    key: over.barcode ?? "k",
    card: "anna",
    title: "T",
    author: "",
    media_type: "Buch",
    library: "Pankow: Bibliothek am Wasserturm",
    shelf_mark: "",
    barcode: "b",
    due_date: "2026-12-30",
    days_left: 10,
    due_group: "later",
    renewals: 0,
    renewal_blocked: false,
    renewable: true,
    note: "",
    cover: null,
    in_bag: null,
    stays_home: false,
    ...over,
  };
}

const L = [
  loan({ barcode: "1", title: "zebra", author: "Adams", due_date: "2026-12-19", days_left: -1, due_group: "overdue" }),
  loan({ barcode: "2", title: "Apfel", author: "Zorn", card: "ben", due_date: "2026-12-22", days_left: 2, due_group: "week", in_bag: "X" }),
  loan({ barcode: "3", title: "mond", author: "Berg", media_type: "DVD", library: "ZLB: AGB", due_date: "2027-01-05", days_left: 16 }),
  loan({ barcode: "4", title: "X", author: "", due_date: "2026-12-22", days_left: 2, due_group: "week" }),
];

describe("loans filters", () => {
  it("filters by card, due group, bag, branch and media", () => {
    expect(filterLoans(L, { ...NO_FILTERS, card: "ben" }).map((l) => l.barcode)).toEqual(["2"]);
    expect(filterLoans(L, { ...NO_FILTERS, due: "overdue" }).map((l) => l.barcode)).toEqual(["1"]);
    expect(filterLoans(L, { ...NO_FILTERS, due: "week" }).map((l) => l.barcode)).toEqual(["2", "4"]);
    expect(filterLoans(L, { ...NO_FILTERS, due: "bag" }).map((l) => l.barcode)).toEqual(["2"]);
    expect(filterLoans(L, { ...NO_FILTERS, branch: "ZLB: AGB" }).map((l) => l.barcode)).toEqual(["3"]);
    expect(filterLoans(L, { ...NO_FILTERS, media: "DVD", card: "ben" })).toEqual([]);
  });

  it("sorts by due date, title (placeholders last) or author", () => {
    expect(sortLoans(L, "due").map((l) => l.barcode)).toEqual(["1", "2", "4", "3"]);
    expect(sortLoans(L, "title").map((l) => l.barcode)).toEqual(["2", "3", "1", "4"]);
    expect(sortLoans(L, "author").map((l) => l.barcode)).toEqual(["1", "3", "2", "4"]);
  });

  it("groups by due date only when sorted so", () => {
    expect(groupLoans(L, "due").map((g) => [g.key, g.loans.length])).toEqual([
      ["overdue", 1],
      ["week", 2],
      ["later", 1],
    ]);
    expect(groupLoans(L, "title").map((g) => g.key)).toEqual([""]);
    expect(groupLoans([], "title")).toEqual([]);
    expect(groupLoans(L.slice(1, 2), "due").map((g) => g.key)).toEqual(["week"]);
  });

  it("counts, branches and media types", () => {
    expect(countLoans(L)).toEqual({ overdue: 1, week: 2, bag: 1 });
    expect(branchesOf(L)).toEqual(["Pankow: Bibliothek am Wasserturm", "ZLB: AGB"]);
    expect(mediaTypesOf(L)).toEqual(["Buch", "DVD"]);
  });

  it("reads the filters from the URL and the sort from storage", () => {
    expect(parseFilters({ card: "anna", due: "bag", branch: 3 }, "author")).toEqual({
      card: "anna",
      due: "bag",
      branch: "",
      media: "",
      sort: "author",
    });
    expect(parseFilters({ due: "soon" }, "nonsense")).toEqual(NO_FILTERS);
  });

  it("due tone and date like the web app", () => {
    expect([dueTone({ days_left: -2 }), dueTone({ days_left: 3 }), dueTone({ days_left: 4 }), dueTone({ days_left: null })]).toEqual([
      "bad",
      "warn",
      "",
      "",
    ]);
    expect(ddmm("2026-12-09")).toBe("09.12.");
    expect(ddmm(null)).toBe("?");
  });
});

describe("media and jackets", () => {
  it("names media like the web app", async () => {
    const { mediaKind } = await import("./loansFilter");
    expect(["Konsolenspiel", "Konventionelles Spiel", "DVD", "Hörspiel CD", "Onleihe eBook", "Buch"].map(mediaKind)).toEqual([
      "console",
      "game",
      "film",
      "audio",
      "ebook",
      "book",
    ]);
  });
  it("colours a jacket like zlib.crc32 % 7", async () => {
    const { jacketColor } = await import("./loansFilter");
    expect(jacketColor("abc")).toBe(["#3d5a80", "#7a4b94", "#2f6f5e", "#9a4a2f", "#5b544a", "#2e5e8c", "#8a3b55"][0x352441c2 % 7]);
  });
});
