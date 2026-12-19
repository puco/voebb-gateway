import type { BookCard, FindCopy, FindHit, Where } from "../api/find";
import {
  allOrNone,
  bookPick,
  branchLabel,
  copiesShown,
  hitPick,
  kmText,
  pickable,
  pickKey,
  toggled,
  validateBookSearch,
  validateDiscoverSearch,
  validateSearchSearch,
  whereTone,
} from "./findLogic";

const b = (short: string, mine = false, km: number | null = null) => ({ name: "X: " + short, short, mine, km });
const where = (mine: string[], other: string[], known = true): Where => ({
  mine: mine.map((s) => b(s, true)),
  other: other.map((s) => b(s)),
  known,
  any: !!(mine.length || other.length),
});

describe("search params", () => {
  it("keeps what the page understands and drops the rest", () => {
    expect(validateSearchSearch({ q: "Kafka", format: "e_book", shelf: "1", view: "cards", pages: "3" })).toEqual({
      q: "Kafka",
      format: "e_book",
      shelf: true,
      view: "cards",
      pages: 3,
    });
    expect(validateSearchSearch({ format: "<x>", view: "grid", pages: 1, shelf: "no" })).toEqual({
      q: undefined,
      format: undefined,
      shelf: undefined,
      view: undefined,
      pages: undefined,
    });
    expect(validateSearchSearch({ pages: 99 }).pages).toBe(10);
  });
  it("reads an ISBN the router parsed as a number as text", () => {
    expect(validateSearchSearch({ q: 9783580633257 }).q).toBe("9783580633257");
    expect(validateBookSearch({ isbn: 9791200000242, title: "T" })).toEqual({ isbn: "9791200000242", title: "T", author: undefined });
    expect(validateDiscoverSearch({ similar: 9791200000242, q: " " })).toMatchObject({ similar: "9791200000242", q: undefined });
  });
});

describe("where", () => {
  it("is green at your libraries, orange elsewhere, red nowhere", () => {
    expect(whereTone(where(["Wasserturm"], ["AGB"]), null)).toBe("ok");
    expect(whereTone(where([], ["AGB"]), true)).toBe("warn");
    expect(whereTone(where([], []), true)).toBe("bad");
    expect(whereTone(where([], ["AGB"], false), null)).toBe("ok"); // no libraries set
  });
  it("falls back to VÖBB's flag without an item page", () => {
    expect(whereTone(null, true)).toBe("ok");
    expect(whereTone(undefined, false)).toBe("bad");
    expect(whereTone(null, null)).toBe("muted");
  });
  it("labels branches with a star or the distance", () => {
    expect(branchLabel(b("Wasserturm", true, 1.3), "en")).toBe("★ Wasserturm");
    expect(branchLabel(b("AGB", false, 3.14), "de")).toBe("AGB · 3,1 km");
    expect(branchLabel(b("Bus", false, null), "en")).toBe("Bus");
    expect(kmText(0.42, "en")).toBe("420 m");
    expect(kmText(12.6, "sk")).toBe("13 km");
  });
});

describe("select mode", () => {
  const hit = (over: Partial<FindHit>): FindHit =>
    ({ item_id: "AK1", isbn: "", full_title: "Serie. - 2. Titel", title: "Titel", author: "A", series: "Serie", number: 2, series_record: false, ...over }) as FindHit;
  it("picks records with their series volume, not whole series", () => {
    expect(hitPick(hit({}))).toEqual({ id: "AK1", isbn: "", title: "Serie. - 2. Titel", author: "A", series: "Serie", no: "2" });
    expect(pickable(hit({}))).toBe(true);
    expect(pickable(hit({ series_record: true }))).toBe(false);
    expect(pickable(hit({ item_id: "" }))).toBe(false);
  });
  it("keys books by ISBN, else title and author", () => {
    const card = { isbn: "", title: "T", authors: ["A", "B"], series: "", series_number: "" } as unknown as BookCard;
    expect(pickKey(bookPick(card))).toBe("T|A");
    expect(pickKey(bookPick({ ...card, isbn: "978" }))).toBe("978");
  });
  it("toggles one and selects all or none", () => {
    const one = toggled(new Set(), "a");
    expect([...one]).toEqual(["a"]);
    expect([...toggled(one, "a")]).toEqual([]);
    expect([...allOrNone(["a", "b"], one)].sort()).toEqual(["a", "b"]);
    expect([...allOrNone(["a", "b"], new Set(["a", "b"]))]).toEqual([]);
  });
});

describe("copies", () => {
  const copies = [{ branch: "A", mine: true }, { branch: "B", mine: false }] as FindCopy[];
  it("shows your libraries' copies unless all are asked for or none are set", () => {
    expect(copiesShown(copies, false, ["A"]).map((c) => c.branch)).toEqual(["A"]);
    expect(copiesShown(copies, true, ["A"])).toHaveLength(2);
    expect(copiesShown(copies, false, [])).toHaveLength(2);
  });
});
