/** Which job buttons the dock shows, and how (pure; jobs/model.test.ts).
 *
 * Left to right: failed ones (until dismissed), result pills (2.5 s after a job finished),
 * queued ones (next to run nearest the running one), the running one rightmost. Actions
 * queued while offline show as dashed "offline" buttons. */
import type { Job } from "../api/types";

export type FabState = "running" | "queued" | "result" | "failed" | "offline";

export type FabItem = {
  id: string;
  state: FabState;
  icon: string;
  /** 0..1, null = indeterminate (total unknown, or waiting) */
  progress: number | null;
  job?: Job;
};

export const RESULT_MS = 2500;
export const FAILED_MS = 10 * 60_000;

export function progressOf(job: Job): number | null {
  if (job.state !== "running" || job.total <= 0) return null;
  return Math.max(0, Math.min(1, job.done / job.total));
}

export function dockItems(
  jobs: Job[],
  nowMs: number,
  dismissed: ReadonlySet<string> = new Set(),
  offline: { id: string; icon: string }[] = [],
): FabItem[] {
  const fab = (job: Job, state: FabState): FabItem => ({
    id: job.id,
    state,
    icon: job.icon,
    progress: progressOf(job),
    job,
  });
  const ago = (job: Job) => nowMs - (job.finished_at ?? job.created_at) * 1000;
  const failed = jobs
    .filter((j) => j.state === "failed" && !dismissed.has(j.id) && ago(j) < FAILED_MS)
    .sort((a, b) => (a.finished_at ?? 0) - (b.finished_at ?? 0))
    .map((j) => fab(j, "failed"));
  const results = jobs
    .filter((j) => j.state === "done" && !dismissed.has(j.id) && ago(j) < RESULT_MS)
    .sort((a, b) => (a.finished_at ?? 0) - (b.finished_at ?? 0))
    .map((j) => fab(j, "result"));
  const queued = jobs
    .filter((j) => j.state === "queued")
    .sort((a, b) => b.created_at - a.created_at || (b.id < a.id ? -1 : 1))
    .map((j) => fab(j, "queued"));
  const running = jobs.filter((j) => j.state === "running").map((j) => fab(j, "running"));
  const pending = offline.map((o) => ({ id: o.id, state: "offline" as const, icon: o.icon, progress: null }));
  return [...failed, ...results, ...pending, ...queued, ...running];
}

/** The next moment the dock changes without an event (a result pill expiring), or null. */
export function nextExpiry(jobs: Job[], nowMs: number): number | null {
  let next: number | null = null;
  for (const j of jobs) {
    if (j.state !== "done" || !j.finished_at) continue;
    const at = j.finished_at * 1000 + RESULT_MS;
    if (at > nowMs && (next === null || at < next)) next = at;
  }
  return next;
}

const RANK: Record<string, number> = { queued: 0, running: 1, done: 2, failed: 2, cancelled: 2 };

/** Newest first, one row per id (an event replaces the stored row). A stale copy never
 * wins: the 202 answer of a fast job can arrive after its "done" event. */
export function upsertJob(list: Job[] | undefined, job: Job): Job[] {
  const old = (list ?? []).find((j) => j.id === job.id);
  if (old && (RANK[old.state] > RANK[job.state] || (old.state === job.state && old.done > job.done)))
    return list ?? [];
  const rest = (list ?? []).filter((j) => j.id !== job.id);
  return [job, ...rest].sort((a, b) => (a.id < b.id ? 1 : -1)).slice(0, 60);
}

export const isActive = (j: Job) => j.state === "queued" || j.state === "running";
