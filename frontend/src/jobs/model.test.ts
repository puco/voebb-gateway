import { dockItems, nextExpiry, progressOf, RESULT_MS, upsertJob } from "./model";
import { job } from "./testing";

const NOW = 2_000_000;

describe("job dock", () => {
  it("shows queued left of the running one, failed and results further left", () => {
    const running = job({ state: "running", done: 3, total: 5, icon: "calendar-clock" });
    const q1 = job({ state: "queued", created_at: 10 });
    const q2 = job({ state: "queued", created_at: 20 });
    const done = job({ state: "done", finished_at: NOW / 1000 - 1 });
    const failed = job({ state: "failed", finished_at: NOW / 1000 - 30, error: "boom" });
    const items = dockItems([running, q1, q2, done, failed], NOW);
    expect(items.map((i) => i.state)).toEqual(["failed", "result", "queued", "queued", "running"]);
    // the next to run (q1) sits nearest the running one
    expect(items[3].id).toBe(q1.id);
    expect(items[4].progress).toBeCloseTo(0.6);
  });

  it("drops results after 2.5 s, cancelled jobs at once, dismissed failures", () => {
    const old = job({ state: "done", finished_at: (NOW - RESULT_MS - 1) / 1000 });
    const cancelled = job({ state: "cancelled", finished_at: NOW / 1000 });
    const failed = job({ state: "failed", finished_at: NOW / 1000 });
    expect(dockItems([old, cancelled, failed], NOW, new Set([failed.id]))).toEqual([]);
  });

  it("knows when the next result pill expires", () => {
    const d = job({ state: "done", finished_at: NOW / 1000 - 1 });
    expect(nextExpiry([d], NOW)).toBe(NOW - 1000 + RESULT_MS);
    expect(nextExpiry([job({ state: "running" })], NOW)).toBeNull();
  });

  it("is indeterminate while the total is unknown or the job waits", () => {
    expect(progressOf(job({ state: "running", total: 0 }))).toBeNull();
    expect(progressOf(job({ state: "queued", total: 4 }))).toBeNull();
  });

  it("shows offline actions as their own buttons", () => {
    const items = dockItems([], NOW, new Set(), [{ id: "m1", icon: "shopping-bag" }]);
    expect(items).toEqual([{ id: "m1", state: "offline", icon: "shopping-bag", progress: null }]);
  });

  it("replaces a job row by id and keeps newest first", () => {
    const a = job({ state: "queued" });
    const b = job({ state: "queued" });
    const list = upsertJob(upsertJob(undefined, a), b);
    const next = upsertJob(list, { ...a, state: "running" });
    expect(next.map((j) => [j.id, j.state])).toEqual([
      [b.id, "queued"],
      [a.id, "running"],
    ]);
  });

  it("keeps the newer state when a stale copy arrives late", () => {
    const done = job({ id: "1", state: "done", done: 3, total: 3 });
    const stale = job({ id: "1", state: "queued", done: 0, total: 3 });
    expect(upsertJob([done], stale)[0].state).toBe("done");
    const r1 = job({ id: "1", state: "running", done: 2, total: 3 });
    expect(upsertJob([r1], job({ id: "1", state: "running", done: 1, total: 3 }))[0].done).toBe(2);
    expect(upsertJob([stale], done)[0].state).toBe("done");
  });
});
