import type { FollowedVolume, Job, Volume } from "../api/types";
import { groupBySub, seriesCheckJob, volumeTag } from "./seriesModel";

const vol = (index: number, over: Partial<Volume> = {}): Volume => ({
  index, number: index + 1, title: `Band ${index + 1}`, author: "", isbn: "", item_id: "", status: "not_checked",
  branches: [], mine: [], earliest_due: null, on_loan_by: "", note: "", series: "", read: false, wished: false,
  next: false, editions: [], ...over,
});

const followed = (over: Partial<FollowedVolume> = {}): FollowedVolume => ({
  key: "k", series: "", number: 1, title: "", isbn: "", status: "", item_id: "", branches: [], earliest_due: null,
  on_loan_by: "", read: false, next: false, after: null, watched: false, ...over,
});

const job = (over: Partial<Job>): Job => ({
  id: "1", kind: "check_series", icon: "", key: "", args: { series: "Reihe", reader: "anna" }, account: "anna",
  state: "done", background: false, done: 1, total: 1, result: {}, error: "", origin: "", created_at: 10,
  started_at: 10, finished_at: 20, ...over,
});

describe("series page", () => {
  it("groups volumes by sub-series in order", () => {
    const groups = groupBySub([vol(0), vol(1, { series: "Spin-off" }), vol(2)]);
    expect(groups.map(([sub, vols]) => [sub, vols.map((v) => v.index)])).toEqual([["", [0, 2]], ["Spin-off", [1]]]);
  });

  it("tags a volume: on loan, read, next, after N, wished", () => {
    expect(volumeTag(vol(0, { status: "on_loan", read: true }))).toEqual({ kind: "on_loan" });
    expect(volumeTag(vol(0, { read: true, next: true }))).toEqual({ kind: "read" });
    expect(volumeTag(vol(0, { next: true }))).toEqual({ kind: "next" });
    expect(volumeTag(vol(0, { next: true }), followed({ next: false, after: 2 }))).toEqual({ kind: "after", after: 2 });
    expect(volumeTag(vol(0, { wished: true }))).toEqual({ kind: "wished" });
    expect(volumeTag(vol(0))).toBeNull();
  });

  it("finds the newest check of this series for this reader, for an hour", () => {
    const jobs = [
      job({ id: "old", created_at: 1 }),
      job({ id: "new", created_at: 5 }),
      job({ id: "ben", args: { series: "Reihe", reader: "ben" }, created_at: 9 }),
      job({ id: "other", kind: "check_wishes", created_at: 9 }),
    ];
    expect(seriesCheckJob(jobs, " Reihe ", "anna", 100)?.id).toBe("new");
    expect(seriesCheckJob(jobs, "Reihe", "anna", 20 + 3601)).toBeUndefined();
    expect(seriesCheckJob(jobs, "Andere", "anna", 100)).toBeUndefined();
  });
});
