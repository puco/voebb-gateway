/** Series page logic without React: sub-series groups, a volume's tag, the latest check. */
import type { FollowedVolume, Job, Volume } from "../api/types";

/** Volumes by sub-series ("" = the series asked for), in their order. */
export function groupBySub(volumes: Volume[]): [string, Volume[]][] {
  const out = new Map<string, Volume[]>();
  for (const v of volumes) out.set(v.series, [...(out.get(v.series) ?? []), v]);
  return [...out];
}

export type VolumeTag =
  | { kind: "read" | "next" | "on_loan" | "wished" }
  | { kind: "after"; after: number };

/** The one tag a volume shows, strongest first: on loan, read, next, after N (in order,
 * from the follow), wished. The follow's in-order state wins over the plain "next". */
export function volumeTag(v: Volume, state?: FollowedVolume): VolumeTag | null {
  if (v.status === "on_loan") return { kind: "on_loan" };
  if (v.read) return { kind: "read" };
  if (state ? state.next : v.next) return { kind: "next" };
  if (state?.after) return { kind: "after", after: state.after };
  if (v.wished) return { kind: "wished" };
  return null;
}

/** How long after a "Check VÖBB" job the page reads the checked state (from the cache). */
export const SERIES_CHECK_FRESH_SECONDS = 3600;

/** The newest check_series job for this series and reader (running, or done lately). */
export function seriesCheckJob(jobs: Job[], name: string, reader: string, now = Date.now() / 1000): Job | undefined {
  const wanted = name.trim().slice(0, 120);
  const mine = jobs
    .filter((j) => j.kind === "check_series" && j.args?.series === wanted && j.args?.reader === reader)
    .sort((a, b) => b.created_at - a.created_at)[0];
  if (!mine) return undefined;
  if (mine.finished_at && now - mine.finished_at > SERIES_CHECK_FRESH_SECONDS) return undefined;
  return mine;
}
