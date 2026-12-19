/** Renew a card's loans, like the web app's /web/renew (renew.html): first VÖBB is asked
 * which loans can be renewed (a dry-run "renew" job - nothing changes), then the ticked ones
 * are renewed (one real "renew" job), then what was renewed and what has to go back.
 *
 * The page never starts VÖBB work by itself: the check starts on a click (Loans "Check
 * renewals", a card chip, "Next card"), the renewal on "Renew selected". The jobs' ids are
 * in the URL (?job= the check, ?done= the renewal), so a reload shows the same answer and
 * never sends anything again. The real renewal is posted once - no retry, not queued
 * offline (hard rule 2). */
import { useMutation, useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { useState } from "react";
import { api, post } from "../api/client";
import { loansQuery } from "../api/queries";
import type { Job, Loan } from "../api/types";
import { useSession } from "../hooks/session";
import { useI18n } from "../i18n";
import { useJobs } from "../jobs/JobsProvider";
import { isActive } from "../jobs/model";
import { jobLine, jobTitle } from "../jobs/labels";
import { Cover } from "../ui/Cover";
import { Icon } from "../ui/Icon";
import { Notice, Stamp, TopBar } from "../ui/Page";
import { ddmm, dueTone, MEDIA_ICONS, mediaKind } from "./loansFilter";
import "../styles/loans.css";

export type RenewSearch = { card?: string; job?: string; done?: string };

export function validateRenewSearch(s: Record<string, unknown>): RenewSearch {
  const str = (v: unknown) => (typeof v === "string" && v ? v : undefined);
  return { card: str(s.card), job: str(s.job), done: str(s.done) };
}

type Result = { barcode: string; title: string; success: boolean; due_date: string | null; message: string };

function resultsOf(job: Job | undefined): Result[] {
  const r = job?.result?.results;
  return Array.isArray(r) ? (r as Result[]) : [];
}

const OLD_DUES = "voebb-renew-old:";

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

/** A job by id: from the live jobs list, else read once (and while it runs). */
function useJobById(id: string | undefined): Job | undefined {
  const { jobs } = useJobs();
  const live = id ? jobs.find((j) => j.id === id) : undefined;
  const fetched = useQuery({
    queryKey: ["job", id],
    queryFn: () => api<Job>(`/jobs/${encodeURIComponent(id!)}`),
    enabled: !!id && !live,
    refetchInterval: (q) => (q.state.data && isActive(q.state.data) ? 1500 : false),
  });
  return live ?? fetched.data;
}

export function RenewPage() {
  const i18n = useI18n();
  const { t } = i18n;
  const { card = "", job: checkId, done: doneId } = useSearch({ from: "/renew" });
  const session = useSession();
  const loans = useQuery(loansQuery).data;
  const check = useStartRenewCheck();
  const cardInfo = session?.cards.find((c) => c.name === card);
  const name = cardInfo?.display_name ?? card;
  const withLoans = (session?.cards ?? []).filter((c) => loans?.loans.some((l) => l.card === c.name));
  const byBarcode = new Map((loans?.loans ?? []).filter((l) => l.card === card).map((l) => [l.barcode, l]));
  const person = loans?.cards.find((c) => c.name === card);

  if (doneId) return <RenewDone card={card} name={name} jobId={doneId} byBarcode={byBarcode} withLoans={withLoans.map((c) => c.name)} />;

  const cardChips =
    withLoans.length > 1 ? (
      <nav className="chips renew-cards" aria-label={t("Card")}>
        {withLoans.map((c) =>
          c.name === card ? (
            <span key={c.name} className="chip active" aria-current="true">
              {c.display_name}
            </span>
          ) : (
            <button key={c.name} type="button" className="chip" disabled={check.isPending} onClick={() => check.mutate(c.name)}>
              {c.display_name}
            </button>
          ),
        )}
      </nav>
    ) : null;

  return (
    <>
      <TopBar title={t("Renew loans")} back sub={t("VÖBB was asked which loans can be renewed. Nothing has changed yet.")} />
      {cardChips}
      {!card || !checkId ? (
        <div className="renew-start">
          {(card ? withLoans.filter((c) => c.name === card) : withLoans).map((c) => (
            <button key={c.name} className="btn primary" disabled={check.isPending} onClick={() => check.mutate(c.name)}>
              <Icon name="refresh-cw" size={16} /> {t("Check renewals")} · {c.display_name}
            </button>
          ))}
          {loans && !withLoans.length ? <p className="muted">{t("Nothing on loan.")}</p> : null}
        </div>
      ) : (
        <RenewCheck key={checkId} card={card} name={name} jobId={checkId} byBarcode={byBarcode} allowed={!!cardInfo?.allow_renew} />
      )}
      {check.error ? <Notice tone="bad">{check.error.message}</Notice> : null}
      {person?.card_expired ? (
        <Notice tone="bad" icon="id-card">
          {person.summary?.card_valid_until
            ? t("Library card expired on {date} - renew it at a branch.", {
                date: i18n.date(person.summary.card_valid_until, { day: "2-digit", month: "2-digit", year: "numeric" }),
              })
            : t("The card has expired.")}
        </Notice>
      ) : null}
    </>
  );
}

function JobWait({ job }: { job: Job | undefined }) {
  const i18n = useI18n();
  return (
    <div className="renew-wait" role="status">
      <Icon name="loader" size={18} className="spinning" />
      <span>
        <b>{job ? jobTitle(job, i18n) : "…"}</b>
        {job ? <span className="muted small"> · {jobLine(job, i18n)}</span> : null}
      </span>
    </div>
  );
}

function RenewCheck({
  card,
  name,
  jobId,
  byBarcode,
  allowed,
}: {
  card: string;
  name: string;
  jobId: string;
  byBarcode: Map<string, Loan>;
  allowed: boolean;
}) {
  const i18n = useI18n();
  const { t, nt } = i18n;
  const job = useJobById(jobId);
  const results = resultsOf(job);
  const renewable = results.filter((r) => r.success);
  const [picked, setPicked] = useState<Set<string> | null>(null);
  const selected = picked ?? new Set(renewable.map((r) => r.barcode));
  const { track } = useJobs();
  const navigate = useNavigate();
  const [failed, setFailed] = useState(false);
  // the real renewal: posted once, never retried or queued (hard rule 2)
  const renew = useMutation({
    mutationFn: (barcodes: string[]) => post<Job>("/renew", { card, barcodes, dry_run: false }),
    retry: 0,
    networkMode: "always",
    onSuccess: (done, barcodes) => {
      track(done);
      const old = Object.fromEntries(barcodes.map((b) => [b, byBarcode.get(b)?.due_date ?? ""]));
      sessionStorage.setItem(OLD_DUES + done.id, JSON.stringify(old));
      void navigate({ to: "/renew", search: { card, done: done.id }, replace: true });
    },
    onError: () => setFailed(true),
  });

  if (!job || isActive(job)) return <JobWait job={job} />;
  if (job.state !== "done")
    return (
      <Notice tone="bad" icon="triangle-alert">
        {jobLine(job, i18n)}
      </Notice>
    );

  const toggle = (barcode: string) => {
    const next = new Set(selected);
    if (next.has(barcode)) next.delete(barcode);
    else next.add(barcode);
    setPicked(next);
  };
  const all = renewable.length > 0 && selected.size === renewable.length;
  return (
    <>
      <p className="renew-for muted small">
        {name} · {nt("{n} loan", "{n} loans", results.length)} · {nt("{n} renewable", "{n} renewable", renewable.length)}
      </p>
      <section className="paper renew-sheet">
        <ul className="lrows">
          <li className={"head" + (allowed && renewable.length > 1 ? " has-all" : "")}>
            <label className="sel-all-cell">
              {allowed && renewable.length > 1 ? (
                <>
                  <input
                    type="checkbox"
                    checked={all}
                    ref={(el) => {
                      if (el) el.indeterminate = selected.size > 0 && !all;
                    }}
                    onChange={() => setPicked(all ? new Set() : new Set(renewable.map((r) => r.barcode)))}
                    aria-label={t("Select all")}
                  />
                  <span className="sel-all-lbl">{t("Select all")}</span>
                </>
              ) : null}
            </label>
            <span className="sec-label title-col">{t("Title")}</span>
            <span className="sec-label">{t("Due")}</span>
            <span className="sec-label">{t("VÖBB says")}</span>
          </li>
          {results.map((r) => {
            const loan = byBarcode.get(r.barcode);
            return (
              <li key={r.barcode} className={r.success ? "" : "off"}>
                <span>
                  {r.success && allowed ? (
                    <input type="checkbox" checked={selected.has(r.barcode)} onChange={() => toggle(r.barcode)} aria-label={r.title} />
                  ) : null}
                </span>
                <Cover cover={loan?.cover} media={loan?.media_type} className="cover" />
                <div className="t">
                  <span className="title">
                    <Icon name={MEDIA_ICONS[mediaKind(loan?.media_type ?? "")]} size={15} className="media" />
                    <span>{r.title}</span>
                  </span>
                  {loan && loan.author.length > 1 ? <span className="sub">{loan.author}</span> : null}
                </div>
                <span className={"due " + (loan ? dueTone(loan) : "")}>{ddmm(r.due_date ?? loan?.due_date)}</span>
                <span className={"says " + (r.success ? "ok" : "bad")}>
                  {r.success ? (
                    r.message || t("renewable")
                  ) : (
                    <>
                      <Stamp tone="bad">{t("Can't renew")}</Stamp>
                      {r.message || t("not renewable")}
                    </>
                  )}
                </span>
              </li>
            );
          })}
        </ul>
        <div className="renew-foot">
          {!allowed ? (
            <span className="notice notice-warn">{t("Renewing is switched off for this card (VOEBB_ALLOW_RENEW).")}</span>
          ) : renewable.length ? (
            <span className="muted small">
              <b>{selected.size}</b> {t("selected · the renewal is one request per card and is never repeated automatically.")}
            </span>
          ) : (
            <span className="muted">{t("Nothing can be renewed right now.")}</span>
          )}
          <Link to="/loans" className="btn">
            {t("Back")}
          </Link>
          {allowed && renewable.length ? (
            <button
              className="btn primary"
              disabled={!selected.size || renew.isPending || failed}
              onClick={() => renew.mutate([...selected])}
            >
              <Icon name="refresh-cw" size={16} /> {t("Renew selected")}
            </button>
          ) : null}
        </div>
      </section>
      {renew.error ? <Notice tone="bad">{renew.error.message}</Notice> : null}
    </>
  );
}

function RenewDone({
  card,
  name,
  jobId,
  byBarcode,
  withLoans,
}: {
  card: string;
  name: string;
  jobId: string;
  byBarcode: Map<string, Loan>;
  withLoans: string[];
}) {
  const i18n = useI18n();
  const { t, nt } = i18n;
  const job = useJobById(jobId);
  const session = useSession();
  const check = useStartRenewCheck();
  const old = (() => {
    try {
      return JSON.parse(sessionStorage.getItem(OLD_DUES + jobId) ?? "{}") as Record<string, string>;
    } catch {
      return {};
    }
  })();
  const later = withLoans.slice(withLoans.indexOf(card) + 1);
  const next = later[0] ? session?.cards.find((c) => c.name === later[0]) : undefined;
  const results = resultsOf(job);
  const ok = results.filter((r) => r.success);
  const bad = results.filter((r) => !r.success);
  const thumb = (barcode: string) => {
    const loan = byBarcode.get(barcode);
    return <Cover cover={loan?.cover} media={loan?.media_type} className="cover" />;
  };
  return (
    <>
      <TopBar title={t("Renew · {name}", { name })} back />
      {!job || isActive(job) ? (
        <JobWait job={job} />
      ) : job.state !== "done" ? (
        <Notice tone="bad" icon="triangle-alert">
          {jobLine(job, i18n)}
        </Notice>
      ) : (
        <div className="renew-done">
          <p className="head-line">
            <Icon name="circle-check" size={17} className={bad.length ? "warn" : "ok"} />
            {bad.length ? t("{ok} renewed, {bad} must go back.", { ok: ok.length, bad: bad.length }) : nt("{n} renewed.", "{n} renewed.", ok.length)}
            {job.finished_at ? <span className="muted small">{t("VÖBB confirmed at {time}.", { time: i18n.time(job.finished_at) })}</span> : null}
          </p>
          {ok.length ? (
            <section className="paper">
              <div className="paper-head">
                <span className="sec-label">
                  <Icon name="refresh-cw" size={13} /> {t("Renewed · {n}", { n: ok.length })}
                </span>
              </div>
              <ul className="lrows">
                {ok.map((r) => {
                  const loan = byBarcode.get(r.barcode);
                  return (
                    <li key={r.barcode}>
                      {thumb(r.barcode)}
                      <div className="t">
                        <span className="title">{r.title}</span>
                        <span className="sub">
                          <Stamp tone="ok">{t("Renewed")}</Stamp>
                          {loan?.renewals ? <span>{t("renewed {n}×", { n: loan.renewals })}</span> : null}
                        </span>
                      </div>
                      <span className="dates">
                        {old[r.barcode] ? <s>{ddmm(old[r.barcode])}</s> : null}
                        <b>{ddmm(r.due_date)}</b>
                      </span>
                    </li>
                  );
                })}
              </ul>
            </section>
          ) : null}
          {bad.length ? (
            <section className="paper">
              <div className="paper-head">
                <span className="sec-label">
                  <Icon name="shopping-bag" size={13} /> {t("Pack these · {n}", { n: bad.length })}
                </span>
              </div>
              <ul className="lrows">
                {bad.map((r) => (
                  <li key={r.barcode}>
                    {thumb(r.barcode)}
                    <div className="t">
                      <span className="title">{r.title}</span>
                      <span className="sub">
                        <Stamp tone="bad">{t("Can't renew")}</Stamp>
                        {r.message ? <span>{r.message}</span> : null}
                      </span>
                    </div>
                    <span className="dates">
                      <b className="bad">{ddmm(old[r.barcode] || r.due_date)}</b>
                    </span>
                  </li>
                ))}
              </ul>
            </section>
          ) : null}
          <div className="done-actions">
            {next ? (
              <button className="btn soft" disabled={check.isPending} onClick={() => check.mutate(next.name)}>
                <Icon name="arrow-right" size={16} /> {t("Next card: {name}", { name: next.display_name })}
              </button>
            ) : null}
            <Link to="/loans" className="btn">
              {t("Back to loans")}
            </Link>
          </div>
        </div>
      )}
    </>
  );
}
