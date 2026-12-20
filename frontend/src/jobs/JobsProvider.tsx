/** Jobs for the whole app: the event stream, the jobs list in the query cache, the dock and
 * the sheet. Pages start jobs through `useJobs().track(job)` (the 202 answer) - the dock
 * shows it at once, the stream keeps it current. */
import { useMutation, useMutationState, useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, post } from "../api/client";
import type { Job } from "../api/types";
import { queriesAfter, queriesFor } from "./invalidate";
import { dockItems, isActive, nextExpiry, upsertJob } from "./model";
import { JobStream, type StreamStatus } from "./stream";
import { JobDock } from "./JobDock";
import { JobSheet } from "./JobSheet";

export const jobsKey = ["jobs"] as const;

type Ctx = {
  jobs: Job[];
  status: StreamStatus;
  track: (job: Job) => void;
  cancel: (id: string) => Promise<void>;
  dismiss: (id: string) => void;
  openSheet: (focus?: string) => void;
};

const JobsContext = createContext<Ctx | null>(null);

export function useJobs(): Ctx {
  const ctx = useContext(JobsContext);
  if (!ctx) throw new Error("useJobs outside JobsProvider");
  return ctx;
}

/** POST to a route that starts a job; the job goes into the dock at once. */
export function useStartJob<V = unknown>(path: string) {
  const qc = useQueryClient();
  return useMutation<Job, Error, V>({
    mutationFn: (v: V) => post<Job>(path, v),
    onSuccess: (job) => qc.setQueryData<Job[]>(jobsKey, (list) => upsertJob(list, job)),
  });
}

/** The newest job with this key (e.g. the site's "Check now"), live. */
export function useJob(key: string | undefined): Job | undefined {
  const { jobs } = useJobs();
  return key ? jobs.find((j) => j.key === key) : undefined;
}

const DISMISSED = "voebb-dismissed-jobs";

function loadDismissed(): Set<string> {
  try {
    return new Set(JSON.parse(sessionStorage.getItem(DISMISSED) ?? "[]") as string[]);
  } catch {
    return new Set();
  }
}

async function fetchJobs(): Promise<Job[]> {
  const [active, recent] = await Promise.all([
    api<{ jobs: Job[] }>("/jobs?active=1"),
    api<{ jobs: Job[] }>("/jobs?limit=30"),
  ]);
  let list: Job[] = [];
  for (const j of [...recent.jobs, ...active.jobs]) list = upsertJob(list, j);
  return list;
}

export function JobsProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const { data: jobs = [] } = useQuery({ queryKey: jobsKey, queryFn: fetchJobs, staleTime: 60_000 });
  const [status, setStatus] = useState<StreamStatus>("connecting");
  const [dismissed, setDismissed] = useState(loadDismissed);
  const [sheet, setSheet] = useState<{ open: boolean; focus?: string }>({ open: false });
  const [now, setNow] = useState(() => Date.now());

  const onJob = useCallback(
    (job: Job) => {
      const before = qc.getQueryData<Job[]>(jobsKey)?.find((j) => j.id === job.id);
      qc.setQueryData<Job[]>(jobsKey, (list) => upsertJob(list, job));
      if (before && isActive(before) && !isActive(job))
        for (const key of queriesAfter(job)) void qc.invalidateQueries({ queryKey: key });
      setNow(Date.now());
    },
    [qc],
  );

  useEffect(() => {
    const stream = new JobStream({
      job: (data) => onJob(data as Job),
      invalidate: (keys) => {
        for (const key of queriesFor(keys)) void qc.invalidateQueries({ queryKey: key });
      },
      reset: () => void qc.invalidateQueries(),
      poll: async () => {
        const list = await fetchJobs();
        for (const j of list.slice().reverse()) onJob(j);
      },
      status: setStatus,
    });
    stream.connect(); // connect first, then fetch: nothing falls between
    void qc.invalidateQueries({ queryKey: jobsKey });
    const wake = () => stream.wake();
    const visible = () => document.visibilityState === "visible" && stream.wake();
    const off = () => stream.offline();
    window.addEventListener("online", wake);
    window.addEventListener("offline", off);
    document.addEventListener("visibilitychange", visible);
    return () => {
      stream.close();
      window.removeEventListener("online", wake);
      window.removeEventListener("offline", off);
      document.removeEventListener("visibilitychange", visible);
    };
  }, [qc, onJob]);

  // result pills leave by themselves
  useEffect(() => {
    const at = nextExpiry(jobs, now);
    if (at === null) return;
    const id = window.setTimeout(() => setNow(Date.now()), at - Date.now() + 30);
    return () => window.clearTimeout(id);
  }, [jobs, now]);

  const paused = useMutationState({
    filters: { status: "pending" },
    select: (m) => ({ paused: m.state.isPaused, key: m.options.mutationKey, id: String(m.mutationId) }),
  });
  const offline = paused
    .filter((m) => m.paused)
    .map((m) => ({ id: "m" + m.id, icon: m.key?.[0] === "renew" ? "calendar-clock" : "shopping-bag" }));

  const dismiss = useCallback((id: string) => {
    setDismissed((prev) => {
      const next = new Set(prev).add(id);
      sessionStorage.setItem(DISMISSED, JSON.stringify([...next].slice(-100)));
      return next;
    });
  }, []);

  const ctx = useMemo<Ctx>(
    () => ({
      jobs,
      status,
      track: onJob,
      cancel: async (id) => onJob(await post<Job>(`/jobs/${id}/cancel`)),
      dismiss,
      openSheet: (focus) => setSheet({ open: true, focus }),
    }),
    [jobs, status, onJob, dismiss],
  );

  const items = dockItems(jobs, now, dismissed, offline);
  return (
    <JobsContext.Provider value={ctx}>
      {children}
      <JobDock items={items} status={status} onOpen={(id) => setSheet({ open: true, focus: id })} />
      <JobSheet
        open={sheet.open}
        focus={sheet.focus}
        onClose={() => setSheet({ open: false })}
        jobs={jobs}
        offline={offline.length}
        status={status}
        cancel={ctx.cancel}
        dismiss={dismiss}
        now={now}
      />
    </JobsContext.Provider>
  );
}
