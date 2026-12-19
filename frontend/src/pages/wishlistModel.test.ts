import { parsePick } from "../api/wishlist";
import type { Job, Reader, Wish } from "../api/types";
import {
  byReader,
  byStatus,
  checkResult,
  groupByReader,
  recentlyFinished,
  sortWishes,
  statusCounts,
} from "./wishlistModel";

const wish = (item_id: string, over: Partial<Wish> = {}): Wish => ({
  item_id, reader: "anna", title: item_id, author: "", series: "", number: null, platform: "",
  status: "unchecked", places: [], more: 0, back: null, magazin: false, magazin_branch: "", cover: "",
  media: "", added_at: 0, checked_at: null, error: "", isbn: "", branches: [], read_by: [], format: null,
  ...over,
});

const reader = (id: string): Reader => ({ id, name: id.toUpperCase(), cards: [id], linked: false });

const job = (over: Partial<Job> = {}): Job => ({
  id: "1", kind: "check_wishes", icon: "", key: "wishlist:all", args: {}, account: "", state: "done",
  background: false, done: 3, total: 3, result: {}, error: "", origin: "", created_at: 0, started_at: 0,
  finished_at: 100, ...over,
});

const rows = [
  wish("a", { status: "lent", back: "2026-12-30", checked_at: 50, title: "Zebra" }),
  wish("b", { status: "shelf", reader: "ben", checked_at: 10, title: "apfel" }),
  wish("c", { status: "nothere", checked_at: null, title: "Birne" }),
  wish("d", { status: "magazin", reader: "ben", checked_at: 30, title: "Äpfel 2" }),
  wish("e", { status: "lent", back: "2026-12-24", title: "Kiwi" }),
];

describe("wishlist filters", () => {
  it("filters by reader and by status; lent covers 'on a shelf elsewhere'", () => {
    expect(byReader(rows, "ben").map((r) => r.item_id)).toEqual(["b", "d"]);
    expect(byReader(rows, "")).toBe(rows);
    expect(byStatus(rows, "lent").map((r) => r.item_id)).toEqual(["a", "c", "e"]);
    expect(byStatus(rows, "magazin").map((r) => r.item_id)).toEqual(["d"]);
    expect(statusCounts(rows)).toEqual({ shelf: 1, magazin: 1, lent: 3 });
  });

  it("sorts by title, availability (soonest back first) and oldest check", () => {
    expect(sortWishes(rows, "added")).toBe(rows);
    expect(sortWishes(rows, "title").map((r) => r.item_id)).toEqual(["b", "d", "c", "e", "a"]);
    expect(sortWishes(rows, "status").map((r) => r.item_id)).toEqual(["b", "d", "c", "e", "a"]);
    expect(sortWishes(rows, "checked").map((r) => r.item_id)).toEqual(["c", "e", "b", "d", "a"]);
  });

  it("groups by reader in the household's order and keeps unknown readers", () => {
    const groups = groupByReader([reader("ben"), reader("anna"), reader("lea")], [...rows, wish("x", { reader: "old" })]);
    expect(groups.map(([r, list]) => [r.id, list.length])).toEqual([["ben", 2], ["anna", 3], ["", 1]]);
  });
});

describe("the check's result", () => {
  it("reads new, errors and why it stopped", () => {
    expect(checkResult(job({ result: { wanted: 8, new: 2, errors: 1, limited: "budget" } }))).toEqual({
      wanted: 8, fresh: 2, errors: 1, limited: "budget",
    });
    expect(checkResult(job({ result: { limited: "nonsense" } })).limited).toBe("");
  });

  it("shows a finished check for an hour", () => {
    expect(recentlyFinished(job({ finished_at: 1000 }), 1000 + 3599)).toBe(true);
    expect(recentlyFinished(job({ finished_at: 1000 }), 1000 + 3601)).toBe(false);
    expect(recentlyFinished(job({ finished_at: null }), 0)).toBe(false);
  });
});

describe("typed list", () => {
  it("reads ISBNs and 'title; author' lines", () => {
    expect(parsePick("978-3-16-148410-0")?.isbn).toBe("9783161484100");
    expect(parsePick("3-16-148410-x")?.isbn).toBe("316148410X");
    expect(parsePick("Die Spur im Schnee; Jonas Feldhaus")).toMatchObject({ title: "Die Spur im Schnee", author: "Jonas Feldhaus" });
    expect(parsePick("Momo")).toMatchObject({ title: "Momo", author: "", isbn: "" });
    expect(parsePick("   ")).toBeNull();
  });
});
