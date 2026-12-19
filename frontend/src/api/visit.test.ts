import { emptyText } from "../pages/Games";
import type { Loan } from "./types";
import { bagged, osmUrl, platformBadge, platformKind, shelfKey, sortLoans } from "./visit";

const loan = (key: string, over: Partial<Loan> = {}): Loan => ({
  key, card: "anna", title: key, author: "", media_type: "Buch", library: "B", shelf_mark: "",
  barcode: key, due_date: null, days_left: null, due_group: "later", renewals: 0,
  renewal_blocked: false, renewable: true, note: "", cover: null, in_bag: null, stays_home: false,
  ...over,
});
const keys = (loans: Loan[]) => loans.map((l) => l.key);

describe("visit sorting", () => {
  it("orders shelf marks like gateway.visit.shelf_key (numbers by value, blanks last)", () => {
    const marks = ["Kaf 10", "", "Kaf 2", "1.2 SONN", "CD Jazz NORD", "0.1 BLUM"];
    const sorted = [...marks].sort((a, b) => (shelfKey(a) < shelfKey(b) ? -1 : 1));
    expect(sorted).toEqual(["0.1 BLUM", "1.2 SONN", "CD Jazz NORD", "Kaf 2", "Kaf 10", ""]);
  });
  it("sorts by title, author, due date and card", () => {
    const loans = [
      loan("b", { title: "Zebra", author: "Adams", due_date: "2026-12-29", card: "ben", shelf_mark: "Kaf 10" }),
      loan("a", { title: "Ähre", author: "", due_date: null, card: "anna", shelf_mark: "Kaf 2" }),
      loan("c", { title: "Mond", author: "Berg", due_date: "2026-12-22", card: "anna", shelf_mark: "" }),
    ];
    const name = (c: string) => ({ anna: "Anna", ben: "Ben" })[c] ?? c;
    expect(keys(sortLoans(loans, "shelf", name))).toEqual(["a", "b", "c"]);
    expect(keys(sortLoans(loans, "title", name))).toEqual(["a", "c", "b"]);
    expect(keys(sortLoans(loans, "author", name))).toEqual(["b", "c", "a"]); // no author last
    expect(keys(sortLoans(loans, "due", name))).toEqual(["c", "b", "a"]); // no date last
    expect(keys(sortLoans(loans, "card", name))).toEqual(["a", "c", "b"]);
  });
  it("lists the bag last packed first", () => {
    const loans = [loan("a"), loan("b"), loan("c")];
    expect(keys(bagged(loans, ["c", "a"]))).toEqual(["a", "c"]);
    expect(bagged(loans, [])).toEqual([]);
  });
  it("links the map", () => {
    expect(osmUrl(52.5, 13.4)).toBe("https://www.openstreetmap.org/?mlat=52.5&mlon=13.4#map=17/52.5/13.4");
  });
});

describe("games", () => {
  it("knows the console family of a platform", () => {
    expect(platformKind("switch2")).toBe("switch");
    expect(platformKind("Nintendo Switch")).toBe("switch");
    expect(platformKind("ps5")).toBe("ps");
    expect(platformKind("PlayStation 4")).toBe("ps");
    expect(platformKind("Xbox Series X")).toBe("xbox");
    expect(platformKind("Brettspiel")).toBe("other");
    expect(platformBadge("Nintendo Switch")).toBe("Switch");
    expect(platformBadge("Nintendo Switch 2")).toBe("Switch 2");
    expect(platformBadge("PlayStation 5")).toBe("PS5");
  });
  it("says why the list is empty", () => {
    const t = (m: string, v?: Record<string, unknown>) => (v?.q ? m.replace("{q}", String(v.q)) : m);
    expect(emptyText(true, "kart", false, { t })).toBe("No game in the index matches 'kart'.");
    expect(emptyText(false, "", false, { t })).toMatch(/still empty/);
    expect(emptyText(true, "", true, { t })).toBe("Nothing found.");
    expect(emptyText(true, "", false, { t })).toBe("No games on the shelf right now.");
  });
});
