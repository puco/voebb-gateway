/** Swipe-left renewals: loans swiped within 3 s become one Renew job per card (one VÖBB
 * login). Until that job has finished, the rows say RENEWING. */
import { useMutation } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useCallback, useEffect, useRef, useState } from "react";
import type { Job, Loan } from "../api/types";
import { post } from "../api/client";
import type { RenewVars } from "../api/mutations";
import { useJobs } from "../jobs/JobsProvider";
import { isActive } from "../jobs/model";

export const BATCH_MS = 3000;

export function useRenewQueue() {
  const { jobs } = useJobs();
  const renew = useMutation<Job, Error, RenewVars>({ mutationKey: ["renew"] });
  const mutate = useRef(renew.mutate);
  useEffect(() => {
    mutate.current = renew.mutate;
  });
  const queue = useRef(new Map<string, Set<string>>());
  const timer = useRef<number | null>(null);
  const [waiting, setWaiting] = useState<string[]>([]);
  const [batches, setBatches] = useState<{ job: string | null; barcodes: string[] }[]>([]);

  const flush = useCallback(() => {
    timer.current = null;
    for (const [card, set] of queue.current) {
      const barcodes = [...set];
      mutate.current(
        { card, barcodes, dry_run: false },
        {
          onSuccess: (job) => setBatches((b) => [...b, { job: job.id, barcodes }]),
          onSettled: () => setWaiting((w) => w.filter((x) => !barcodes.includes(x))),
        },
      );
    }
    queue.current = new Map();
  }, []);

  useEffect(
    () => () => {
      if (timer.current) {
        window.clearTimeout(timer.current);
        flush();
      }
    },
    [flush],
  );

  const add = useCallback(
    (loan: Loan) => {
      if (!loan.barcode) return;
      const set = queue.current.get(loan.card) ?? new Set<string>();
      set.add(loan.barcode);
      queue.current.set(loan.card, set);
      setWaiting((w) => [...w, loan.barcode]);
      if (timer.current) window.clearTimeout(timer.current);
      timer.current = window.setTimeout(flush, BATCH_MS);
    },
    [flush],
  );

  const activeIds = new Set(jobs.filter(isActive).map((j) => j.id));
  const renewingSet = new Set<string>(waiting);
  for (const b of batches) if (b.job && activeIds.has(b.job)) for (const x of b.barcodes) renewingSet.add(x);
  const renewing = (loan: Loan) => !!loan.barcode && renewingSet.has(loan.barcode);
  return { add, renewing };
}

/** Ask VÖBB which of a card's loans can be renewed (2 requests, a job), then show the answer. */
export function useStartRenewCheck() {
  const { track } = useJobs();
  const navigate = useNavigate();
  return useMutation({
    mutationFn: (card: string) => post<Job>("/renew", { card, barcodes: null, dry_run: true }),
    onSuccess: (job, card) => {
      track(job);
      void navigate({ to: "/renew", search: { card, job: job.id } });
    },
  });
}
