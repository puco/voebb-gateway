import { QueryClient } from "@tanstack/react-query";
import type { LoanExtras } from "./loans";
import { afterReadMark, bookHref, readingWithout, setMark, sortMarks, whoButtons, withoutReturned, type Mark, type Pending, type Reading } from "./reading";

const mark = (key: string, read_on: string, marked_at: number): Mark => ({
  key, read_on, marked_at, title: key, author: "", isbn: "", item_id: "", marked_by: "", read_on_text: "",
});
const pending = (card: string, key: string) => ({ card, key, readers: [card] }) as Pending;

describe("reading", () => {
  it("sorts newest read first, a month before its days' undated, undated last by marking", () => {
    const sorted = sortMarks([
      mark("undated-old", "", 1),
      mark("2024", "2024", 5),
      mark("2025-03", "2025-03", 2),
      mark("undated-new", "", 9),
      mark("2025-03-12", "2025-03-12", 3),
    ]);
    expect(sorted.map((m) => m.key)).toEqual(["2025-03-12", "2025-03", "2024", "undated-new", "undated-old"]);
  });
  it("offers the card's readers first, the rest as someone else", () => {
    const p = { readers: ["lea", "mia"] } as Pending;
    expect(whoButtons(p, ["anna", "lea", "mia"], "anna")).toEqual({ first: ["lea", "mia"], others: ["anna"] });
    const nobody = { readers: [] as string[] } as Pending;
    expect(whoButtons(nobody, ["anna", "ben"], "ben")).toEqual({ first: ["ben"], others: ["anna"] });
  });
  it("links a book to its record, else the book page", () => {
    expect(bookHref({ item_id: "AK1", isbn: "978", title: "T", author: "" })).toBe("/app/item/AK1");
    expect(bookHref({ item_id: "", isbn: "978", title: "Der Process", author: "" })).toBe("/app/book?isbn=978&title=Der+Process");
  });
});

describe("one mark everywhere", () => {
  const extras = {
    loans: [
      { card: "anna", key: "1", marked: {} },
      { card: "ben", key: "1", marked: { ben: "978" } },
    ],
    returned: [pending("anna", "a"), pending("anna", "b")],
  } as unknown as LoanExtras;

  it("sets and clears a reader's mark on one loan", () => {
    const on = setMark(extras, "anna", "1", "anna", "…");
    expect(on.loans.map((l) => l.marked)).toEqual([{ anna: "…" }, { ben: "978" }]);
    expect(setMark(on, "anna", "1", "anna", "").loans[0].marked).toEqual({});
    expect(extras.loans[0].marked).toEqual({}); // not changed in place
  });

  it("drops an answered returned loan from Loans and Reading alike", () => {
    const gone = (r: { card: string; key: string }) => r.card === "anna" && r.key === "a";
    expect(withoutReturned(extras, gone).returned.map((r) => r.key)).toEqual(["b"]);
    const reading = { pending: extras.returned, marks: [] } as unknown as Reading;
    expect(readingWithout(reading, gone).pending.map((r) => r.key)).toEqual(["b"]);
  });

  it("refetches every view that shows a mark after a write", () => {
    const qc = new QueryClient();
    const keys = [
      ["loans", "extras"],
      ["reading", "anna"],
      ["item", "AK1", "anna", ""],
      ["item", "book", "978", "", "", "anna"],
      ["search", "Kafka"],
      ["discover", ""],
      ["series", "Woodwalkers"],
      ["wishlist", "anna"],
    ];
    for (const key of [...keys, ["loans"], ["visit", "x"]]) qc.setQueryData(key, {});
    afterReadMark(qc);
    const stale = qc.getQueryCache().getAll().filter((q) => q.state.isInvalidated).map((q) => JSON.stringify(q.queryKey));
    expect(stale.sort()).toEqual(keys.map((k) => JSON.stringify(k)).sort()); // not the loans list or visits
  });
});
