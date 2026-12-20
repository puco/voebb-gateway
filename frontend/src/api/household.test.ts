import { filterLibraries, firstSelected, leftTone, pct, shortHours, toggleCard, type Library } from "./household";

const lib = (name: string, open_now: boolean, fav: boolean) => ({ name, open_now, fav }) as Library;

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
