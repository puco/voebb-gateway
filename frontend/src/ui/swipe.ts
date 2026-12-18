/** Swipe rules from the design's "Swipe · Spec" (pure; swipe.test.ts).
 * - starts only after 12 px sideways and when the angle is under 30° (scrolling stays free)
 * - not from the left 24 px of the screen (the system back swipe)
 * - past 35 % of the row's width the action is armed (haptic tick), letting go commits
 * - a refused direction resists: rubber band, at most 120 px, then springs back */

export const SLOP = 12;
export const EDGE = 24;
export const THRESHOLD = 0.35;
export const RUBBER = 120;
const TAN30 = Math.tan(Math.PI / 6);

export type Axis = "x" | "y" | null;

/** Decide the gesture's axis once the finger moved far enough (null = not yet). */
export function lockAxis(dx: number, dy: number): Axis {
  const ax = Math.abs(dx);
  const ay = Math.abs(dy);
  if (ax < SLOP && ay < SLOP) return null;
  return ay <= ax * TAN30 && ax >= SLOP ? "x" : "y";
}

export function startsSwipe(clientX: number): boolean {
  return clientX > EDGE;
}

/** Where the row sits for a finger offset: free when allowed, a rubber band when refused,
 * nothing when that direction has no action at all. */
export function rowOffset(dx: number, allowed: boolean | null): number {
  if (allowed === null) return 0;
  if (allowed) return dx;
  const sign = Math.sign(dx);
  return sign * RUBBER * (1 - Math.exp(-Math.abs(dx) / RUBBER));
}

export function armed(dx: number, width: number): boolean {
  return width > 0 && Math.abs(dx) >= width * THRESHOLD;
}
