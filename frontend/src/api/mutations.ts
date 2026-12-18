/** Writes with a default mutationFn (setMutationDefaults), so ones queued while offline
 * resume after a reload (queryClient.resumePausedMutations in main.tsx). Bag and "stays
 * home" are optimistic: the row moves on tap, a refusal moves it back. */
import type { QueryClient } from "@tanstack/react-query";
import { jobsKey } from "../jobs/JobsProvider";
import { upsertJob } from "../jobs/model";
import { post } from "./client";
import type { BagOut, Job, KeepOut, Loans, Visit } from "./types";

export type BagVars = { branch: string; key: string; put: "in" | "out" | ""; clear?: boolean };
export type KeepVars = { branch: string; key: string; put: "in" | "out" };
export type RenewVars = { card: string; barcodes: string[] | null; dry_run: boolean };

type Snapshot = { visits: [readonly unknown[], Visit | undefined][]; loans: Loans | undefined };

function snapshot(qc: QueryClient): Snapshot {
  return { visits: qc.getQueriesData<Visit>({ queryKey: ["visit"] }), loans: qc.getQueryData<Loans>(["loans"]) };
}

function restore(qc: QueryClient, s: Snapshot) {
  for (const [key, data] of s.visits) qc.setQueryData(key, data);
  qc.setQueryData(["loans"], s.loans);
}

/** The visit page and the loans list after a bag move, before the server answers. */
export function applyBag(visit: Visit, key: string, inBag: boolean): Visit {
  const r = visit.return;
  if (!r) return visit;
  const bag = r.bag.filter((k) => k !== key).concat(inBag ? [key] : []);
  const mark = <T extends { key: string; in_bag?: string | null }>(l: T): T =>
    l.key === key ? { ...l, in_bag: inBag ? visit.branch : null } : l;
  const loans = r.loans.map(mark);
  const extra = r.extra.map(mark);
  const packed = [...loans, ...extra].filter((l) => bag.includes(l.key)).length;
  return {
    ...visit,
    return: { ...r, bag, loans, extra, packed, percent: r.total ? Math.round((100 * packed) / r.total) : 0 },
  };
}

export function applyKeep(visit: Visit, key: string, stay: boolean): Visit {
  const r = visit.return;
  if (!r) return visit;
  const all = [...r.loans, ...r.kept];
  const loan = all.find((l) => l.key === key);
  if (!loan) return visit;
  const moved = { ...loan, stays_home: stay, in_bag: stay ? null : loan.in_bag };
  const loans = stay ? r.loans.filter((l) => l.key !== key) : [...r.loans.filter((l) => l.key !== key), moved];
  const kept = stay ? [...r.kept.filter((l) => l.key !== key), moved] : r.kept.filter((l) => l.key !== key);
  const bag = stay ? r.bag.filter((k) => k !== key) : r.bag;
  return { ...visit, return: { ...r, loans, kept, bag, total: loans.length + r.extra.length } };
}

export function registerMutations(qc: QueryClient): void {
  qc.setMutationDefaults(["bag"], {
    mutationFn: (v: BagVars) => post<BagOut>("/visit/bag", v),
    onMutate: async (v: BagVars) => {
      await qc.cancelQueries({ queryKey: ["visit"] });
      const before = snapshot(qc);
      qc.setQueriesData<Visit>({ queryKey: ["visit", v.branch] }, (old) =>
        old?.return ? applyBag(old, v.key, v.put === "in") : old,
      );
      qc.setQueryData<Loans>(["loans"], (old) =>
        old
          ? { ...old, loans: old.loans.map((l) => (l.key === v.key ? { ...l, in_bag: v.put === "in" ? v.branch : null } : l)) }
          : old,
      );
      return before;
    },
    onError: (_e, _v, before) => before && restore(qc, before as Snapshot),
    onSettled: (_d, _e, v) => {
      void qc.invalidateQueries({ queryKey: ["visit", (v as BagVars).branch] });
      void qc.invalidateQueries({ queryKey: ["loans"] });
    },
  });
  qc.setMutationDefaults(["keep"], {
    mutationFn: (v: KeepVars) => post<KeepOut>("/visit/keep", v),
    onMutate: async (v: KeepVars) => {
      await qc.cancelQueries({ queryKey: ["visit"] });
      const before = snapshot(qc);
      qc.setQueriesData<Visit>({ queryKey: ["visit", v.branch] }, (old) =>
        old?.return ? applyKeep(old, v.key, v.put === "in") : old,
      );
      return before;
    },
    onError: (_e, _v, before) => before && restore(qc, before as Snapshot),
    onSettled: (_d, _e, v) => {
      void qc.invalidateQueries({ queryKey: ["visit", (v as KeepVars).branch] });
      void qc.invalidateQueries({ queryKey: ["loans"] });
    },
  });
  // jobs: the 202 answer goes straight into the dock (also for ones resumed after a reload)
  const startJob = (path: string) => ({
    mutationFn: (v: unknown) => post<Job>(path, v),
    onSuccess: (job: Job) => qc.setQueryData<Job[]>(jobsKey, (list) => upsertJob(list, job)),
  });
  qc.setMutationDefaults(["renew"], startJob("/renew"));
  qc.setMutationDefaults(["refresh"], startJob("/loans/refresh"));
  qc.setMutationDefaults(["check"], startJob("/visit/check"));
}
