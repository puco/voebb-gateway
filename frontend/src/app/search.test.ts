import { validateBookSearch, validateSearchSearch } from "../pages/findLogic";
import { validateRenewSearch } from "../pages/Renew";
import { flag, parseSearch, stringifySearch } from "./search";

describe("search params in the URL", () => {
  it("writes plain strings without JSON quotes", () => {
    expect(stringifySearch({ card: "Anna", job: "123" })).toBe("?card=Anna&job=123");
    expect(stringifySearch({ isbn: "9783580633257", title: "Der Process" })).toBe("?isbn=9783580633257&title=Der+Process");
    expect(stringifySearch({ q: "true" })).toBe("?q=true");
    expect(stringifySearch({ a: undefined, b: null })).toBe("");
  });

  it("reads values back as strings", () => {
    expect(parseSearch("?job=123&isbn=9783580633257")).toEqual({ job: "123", isbn: "9783580633257" });
    expect(parseSearch("isbn=0306406152&x=080442957X")).toEqual({ isbn: "0306406152", x: "080442957X" });
    expect(parseSearch("")).toEqual({});
  });

  it("round-trips what the pages put in", () => {
    const cases: Record<string, unknown>[] = [
      { card: "Anna", job: "123" },
      { isbn: "0306406152", title: "Ä \"quoted\" & more", author: "O'Brien" },
      { isbn: "080442957X" },
      { q: "{not json}", format: "e_book" },
      { q: "[1,2]" },
      { q: "-3" },
      { q: "null" },
      { q: '"already quoted"' },
    ];
    for (const c of cases) {
      const back = parseSearch(stringifySearch(c));
      // a value that itself is a JSON string literal loses its quotes (the price of old links)
      const want = Object.fromEntries(Object.entries(c).map(([k, v]) => [k, v === '"already quoted"' ? "already quoted" : v]));
      expect(back).toEqual(want);
    }
  });

  it("gives the pages the types they want", () => {
    const search = parseSearch(stringifySearch({ q: "Kafka", shelf: true, pages: 3, view: "cards" }));
    expect(validateSearchSearch(search)).toEqual({ q: "Kafka", format: undefined, shelf: true, view: "cards", pages: 3 });
    expect(validateBookSearch(parseSearch(stringifySearch({ isbn: "0306406152" }))).isbn).toBe("0306406152");
    expect(validateRenewSearch(parseSearch(stringifySearch({ card: "Anna", job: "123" })))).toEqual({ card: "Anna", job: "123", done: undefined });
  });

  it("still reads old links with JSON-quoted values", () => {
    expect(parseSearch("?job=%22123%22&card=%22Anna%22")).toEqual({ job: "123", card: "Anna" });
    expect(validateBookSearch(parseSearch("?isbn=%229783580633257%22")).isbn).toBe("9783580633257");
    expect(validateSearchSearch(parseSearch("?q=Kafka&shelf=true&pages=2")).shelf).toBe(true);
    expect(parseSearch('?q=%22broken')).toEqual({ q: '"broken' });
  });

  it("reads a yes/no flag", () => {
    expect([true, 1, "1", "true"].map(flag)).toEqual([true, true, true, true]);
    expect([false, 0, "0", "no", "", undefined].map(flag)).toEqual([undefined, undefined, undefined, undefined, undefined, undefined]);
  });
});

describe("order page: where Back goes", () => {
  it("accepts in-app paths only", async () => {
    const { isAppPath, validateOrderSearch } = await import("../pages/Order");
    expect(isAppPath("/app/item/AK1")).toBe(true);
    expect(isAppPath("/app/wishlist")).toBe(true);
    for (const bad of ["//evil.example", "/app//evil", "https://x", "/web/", "/app/", "\\app\\x", undefined, 5])
      expect(isAppPath(bad)).toBe(false);
    expect(validateOrderSearch({ item_id: "AK1", next: "/app/item/AK1" }).next).toBe("/app/item/AK1");
    expect(validateOrderSearch({ item_id: "AK1", next: "https://x" }).next).toBeUndefined();
  });
});
