import { queriesAfter, queriesFor } from "./invalidate";
import { job } from "./testing";

describe("invalidate keys", () => {
  it("maps cache keys to the views that show them, once each", () => {
    expect(queriesFor(["account:anna", "account:ben"])).toEqual([["loans"], ["visit"], ["cards"]]);
    expect(queriesFor(["item:AK1"])).toEqual([["item", "AK1"], ["visit"], ["wishlist"], ["series"]]);
    expect(queriesFor(["wishlist:anna"])).toEqual([["wishlist"], ["visit"]]);
  });
  it("refetches after a finished job by its kind", () => {
    expect(queriesAfter(job({ kind: "renew" }))).toEqual([["loans"], ["visit"]]);
    expect(queriesAfter(job({ kind: "canary" }))).toEqual([["status"]]);
  });
});
