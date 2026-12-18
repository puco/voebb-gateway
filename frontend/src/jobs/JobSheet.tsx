import { useState } from "react";
import type { Job } from "../api/types";
import { useI18n } from "../i18n";
import { Icon } from "../ui/Icon";
import { Sheet } from "../ui/Sheet";
import { jobLine, jobTitle } from "./labels";
import { isActive } from "./model";
import type { StreamStatus } from "./stream";

/** All jobs of today: running, waiting (cancel), finished (result), failed (details). */
export function JobSheet({
  open,
  focus,
  onClose,
  jobs,
  offline,
  status,
  cancel,
  dismiss,
  now,
}: {
  now: number;
  open: boolean;
  focus?: string;
  onClose: () => void;
  jobs: Job[];
  offline: number;
  status: StreamStatus;
  cancel: (id: string) => Promise<void>;
  dismiss: (id: string) => void;
}) {
  const i18n = useI18n();
  const { t, nt, time } = i18n;
  const [details, setDetails] = useState<string | null>(null);
  const today = jobs.filter((j) => now / 1000 - j.created_at < 86400 || isActive(j));
  const shown = today.slice(0, 8);
  const running = jobs.filter((j) => j.state === "running").length;
  const waiting = jobs.filter((j) => j.state === "queued").length;
  const head = [
    nt("{n} running", "{n} running", running),
    nt("{n} waiting", "{n} waiting", waiting),
    offline ? nt("{n} offline", "{n} offline", offline) : "",
    status === "polling" ? t("no live connection") : status === "offline" ? t("offline") : "",
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <Sheet
      open={open}
      onClose={onClose}
      label={t("Jobs")}
      title={
        <>
          <h2>{t("Jobs")}</h2>
          <p className="muted small">{head}</p>
        </>
      }
    >
      {shown.length === 0 ? <p className="muted pad">{t("Nothing running.")}</p> : null}
      <ul className="job-rows">
        {shown.map((job) => {
          const tone =
            job.state === "failed" ? "bad" : job.state === "done" ? "ok" : job.state === "running" ? "brand" : "muted";
          const open = details === job.id || (focus === job.id && job.state === "failed" && details === null);
          const results = Array.isArray(job.result?.results)
            ? (job.result.results as { title?: string; success?: boolean; message?: string; due_date?: string }[])
            : [];
          return (
            <li key={job.id} className={"job-row" + (focus === job.id ? " focus" : "")}>
              <span className={`job-icon tone-${tone}`}>
                <Icon name={job.icon} size={17} />
              </span>
              <div className="row-text">
                <span className="row-title">{jobTitle(job, i18n)}</span>
                <span className={"row-sub" + (job.state === "failed" ? " bad" : "")}>
                  {jobLine(job, i18n)}
                  {job.finished_at ? <span className="muted"> · {time(job.finished_at)}</span> : null}
                </span>
                {open && (results.length > 0 || job.error) ? (
                  <ul className="job-details">
                    {job.error ? <li className="bad">{job.error}</li> : null}
                    {results.slice(0, 20).map((r, i) => (
                      <li key={i} className={r.success ? "ok" : "bad"}>
                        {r.title}
                        {r.due_date ? ` → ${i18n.date(r.due_date)}` : ""}
                        {!r.success && r.message ? ` – ${r.message}` : ""}
                      </li>
                    ))}
                  </ul>
                ) : null}
              </div>
              {job.state === "queued" ? (
                <button className="btn small" onClick={() => void cancel(job.id)}>
                  {t("Cancel")}
                </button>
              ) : job.state === "failed" || results.length ? (
                <button
                  className="btn small"
                  aria-expanded={open}
                  onClick={() => {
                    setDetails(open ? "" : job.id);
                    if (job.state === "failed") dismiss(job.id);
                  }}
                >
                  {t("Details")}
                </button>
              ) : null}
            </li>
          );
        })}
      </ul>
      {today.length > shown.length ? (
        <p className="muted small pad">{nt("{n} earlier today", "{n} earlier today", today.length - shown.length)}</p>
      ) : null}
    </Sheet>
  );
}
