import {
  bookHref,
  filterLibraries,
  firstSelected,
  leftTone,
  pct,
  shortHours,
  sortMarks,
  toggleCard,
  whoButtons,
  type Library,
  type Mark,
  type Pending,
} from "./household";

const mark = (key: string, read_on: string, marked_at: number): Mark => ({
  key, read_on, marked_at, title: key, author: "", isbn: "", item_id: "", marked_by: "", read_on_text: "",
});
const lib = (name: string, open_now: boolean, fav: boolean) => ({ name, open_now, fav }) as Library;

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

describe("household", () => {
  it("keeps picked cards in the household's order (the first sets the libraries)", () => {
    const all = ["anna", "ben", "lea"];
    expect(toggleCard(all, ["lea"], "anna")).toEqual(["anna", "lea"]);
    expect(toggleCard(all, ["anna", "lea"], "anna")).toEqual(["lea"]);
  });
});

describe("libraries", () => {
  const rows = [lib("A", false, false), lib("B", true, true), lib("C", true, false), lib("D", false, true)];
  it("filters by open now and mine, together", () => {
    expect(filterLibraries(rows, { open: false, mine: false })).toHaveLength(4);
    expect(filterLibraries(rows, { open: true, mine: false }).map((r) => r.name)).toEqual(["B", "C"]);
    expect(filterLibraries(rows, { open: false, mine: true }).map((r) => r.name)).toEqual(["B", "D"]);
    expect(filterLibraries(rows, { open: true, mine: true }).map((r) => r.name)).toEqual(["B"]);
  });
  it("selects the first of the reader's libraries, else the nearest", () => {
    expect(firstSelected(rows)?.name).toBe("B");
    expect(firstSelected([lib("X", false, false)])?.name).toBe("X");
    expect(firstSelected([])).toBeUndefined();
  });
  it("shortens hours like the web page", () => {
    expect(shortHours("08:00–22:00")).toBe("08–22");
    expect(shortHours("10:30–19:00")).toBe("10:30–19");
  });
});

describe("status", () => {
  it("colours what is left of the budget", () => {
    expect(leftTone({ remaining: 0, budget: 300 })).toBe("bad");
    expect(leftTone({ remaining: 40, budget: 300 })).toBe("warn");
    expect(leftTone({ remaining: 200, budget: 300 })).toBe("ok");
    expect(pct(1, 3)).toBe(33.3);
    expect(pct(1, 0)).toBe(0);
  });
});
