import { armed, lockAxis, RUBBER, rowOffset, startsSwipe } from "./swipe";

describe("swipe rules", () => {
  it("waits for 12 px, then picks the axis by the 30° angle", () => {
    expect(lockAxis(8, 2)).toBeNull();
    expect(lockAxis(20, 5)).toBe("x");
    expect(lockAxis(20, 15)).toBe("y"); // ~37°: a scroll
    expect(lockAxis(2, 14)).toBe("y");
  });
  it("leaves the left screen edge to the system back gesture", () => {
    expect(startsSwipe(10)).toBe(false);
    expect(startsSwipe(40)).toBe(true);
  });
  it("arms past 35 % of the width", () => {
    expect(armed(130, 390)).toBe(false);
    expect(armed(-137, 390)).toBe(true);
  });
  it("follows the finger when allowed, resists when refused, ignores missing actions", () => {
    expect(rowOffset(150, true)).toBe(150);
    const r = rowOffset(-400, false);
    expect(r).toBeLessThan(0);
    expect(Math.abs(r)).toBeLessThan(RUBBER);
    expect(rowOffset(50, null)).toBe(0);
  });
});
