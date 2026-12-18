import { applyBag, applyKeep } from "./mutations";
import type { Loan, Visit } from "./types";

const loan = (key: string, over: Partial<Loan> = {}): Loan => ({
  key, card: "anna", title: key, author: "", media_type: "Buch", library: "B", shelf_mark: "",
  barcode: key, due_date: null, days_left: null, due_group: "later", renewals: 0,
  renewal_blocked: false, renewable: true, note: "", cover: null, in_bag: null, stays_home: false,
  ...over,
});

const visit = (): Visit => ({
  branch: "B", site: "B", cards: [], sites: [],
  return: { loans: [loan("a"), loan("b")], kept: [], extra: [], bag: [], renew_results: {},
    packed: 0, total: 2, percent: 0, fee: 0, extra_fees: 0 },
  find: null, pickup: null,
});

describe("optimistic visit updates", () => {
  it("packs and unpacks", () => {
    const v = applyBag(visit(), "a", true);
    expect(v.return!.bag).toEqual(["a"]);
    expect(v.return!.packed).toBe(1);
    expect(v.return!.percent).toBe(50);
    expect(v.return!.loans[0].in_bag).toBe("B");
    expect(applyBag(v, "a", false).return!.packed).toBe(0);
  });
  it("a loan that stays home leaves the bag and the count", () => {
    const v = applyKeep(applyBag(visit(), "a", true), "a", true);
    expect(v.return!.bag).toEqual([]);
    expect(v.return!.kept.map((l) => l.key)).toEqual(["a"]);
    expect(v.return!.total).toBe(1);
    expect(applyKeep(v, "a", false).return!.loans.map((l) => l.key)).toEqual(["b", "a"]);
  });
});
