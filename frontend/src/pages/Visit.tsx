import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { useState } from "react";
import { returnCheckQuery, visitQuery } from "../api/queries";
import { post } from "../api/client";
import type { Job, Loan, ShelfMiss, Visit, WishAt } from "../api/types";
import { readerName, useReader } from "../hooks/reader";
import { upsertJob } from "../jobs/model";
import { jobsKey } from "../jobs/JobsProvider";
import { useRenewQueue } from "../hooks/renew";
import { renewRefusal, useCards } from "../hooks/session";
import { useI18n } from "../i18n";
import { useJobs } from "../jobs/JobsProvider";
import { isActive } from "../jobs/model";
import { Cover } from "../ui/Cover";
import { Icon } from "../ui/Icon";
import { Empty, Notice, Section, Stamp, TopBar } from "../ui/Page";
import { LoanRow, LoanSheet } from "./loanParts";

export type VisitTab = "return" | "find" | "pickup";
export type VisitSearch = { branch?: string; tab?: VisitTab };
const LAST = "voebb-visit-branch";

export function validateVisitSearch(s: Record<string, unknown>): VisitSearch {
  const tab = s.tab === "find" || s.tab === "pickup" || s.tab === "return" ? s.tab : undefined;
  return { branch: typeof s.branch === "string" && s.branch ? s.branch : undefined, tab };
}

export function VisitPage() {
  const search = useSearch({ strict: false }) as VisitSearch;
  const branch = search.branch ?? "";
  if (!branch) return <ChooseLibrary />;
  return <SiteVisit branch={branch} tab={search.tab ?? "return"} />;
}

/** The first screen: where are you going? Sites with loans first, then by distance. */
function ChooseLibrary() {
  const { t, nt } = useI18n();
  const { reader } = useReader();
  const { data, isPending } = useQuery(visitQuery("", reader));
  const last = localStorage.getItem(LAST);
  const sites = data?.sites ?? [];
  return (
    <>
      <TopBar title={t("Visit")} icon="map-pin" />
      <p className="lead pad">{t("Which library are you going to?")}</p>
      {isPending && !data ? <div className="skeleton pad" style={{ height: 180, margin: 16 }} /> : null}
      <ul className="sheet-list site-list">
        {sites.map((s) => (
          <li key={s.branch}>
            <Link to="/visit" search={{ branch: s.branch }} className="row site-row" onClick={() => localStorage.setItem(LAST, s.branch)}>
              <Icon name="building-2" size={20} className="row-icon" />
              <span className="row-text">
                <span className="row-title">
                  {s.site}
                  {s.branch === last ? <span className="muted small"> · {t("last time")}</span> : null}
                </span>
                <span className="row-sub">
                  {s.loans ? <span>{nt("{n} to return", "{n} to return", s.loans)}</span> : null}
                  {s.overdue ? <span className="bad">{nt("{n} overdue", "{n} overdue", s.overdue)}</span> : null}
                  {s.shelf ? <span className="ok">{nt("{n} wish on the shelf", "{n} wishes on the shelf", s.shelf)}</span> : null}
                  {s.km !== null && s.km !== undefined ? <span>{s.km.toFixed(1)} km</span> : null}
                </span>
              </span>
              <Icon name="chevron-right" size={18} className="muted" />
            </Link>
          </li>
        ))}
      </ul>
      {data && !sites.length ? <Empty icon="map-pin" title={t("No libraries yet.")} /> : null}
    </>
  );
}

function SiteVisit({ branch, tab }: { branch: string; tab: VisitTab }) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const { reader } = useReader();
  const { data, error } = useQuery(visitQuery(branch, reader));
  const setTab = (next: VisitTab) => void navigate({ to: "/visit", search: { branch, tab: next }, replace: true });
  const counts = {
    return: data?.return ? data.return.total : undefined,
    find: data?.find ? data.find.shelf.length + data.find.magazin.length : undefined,
    pickup: data?.pickup ? data.pickup.ready.reduce((n, r) => n + r.ready_for_pickup, 0) : undefined,
  };
  return (
    <>
      <TopBar title={data?.site ?? branch} icon="map-pin">
        <Link to="/visit" search={{}} className="btn small" aria-label={t("Choose library")}>
          {t("Change")}
        </Link>
      </TopBar>
      <div className="segmented" role="tablist">
        {(
          [
            ["return", t("Return"), "undo-2"],
            ["find", t("Find"), "search"],
            ["pickup", t("Pick up"), "package"],
          ] as const
        ).map(([id, label, icon]) => (
          <button key={id} role="tab" aria-selected={tab === id} className={tab === id ? "on" : ""} onClick={() => setTab(id)}>
            <Icon name={icon} size={15} /> {label}
            {counts[id] ? <span className="seg-count">{counts[id]}</span> : null}
          </button>
        ))}
      </div>
      {error && !data ? <Notice tone="bad">{error.message}</Notice> : null}
      {!data ? <div className="skeleton" style={{ height: 240, margin: 16 }} /> : null}
      {data && tab === "return" ? <ReturnTab visit={data} /> : null}
      {data && tab === "find" ? <FindTab visit={data} /> : null}
      {data && tab === "pickup" ? <PickupTab visit={data} /> : null}
    </>
  );
}

// ------------------------------------------------------------------ return

function ReturnTab({ visit }: { visit: Visit }) {
  const i18n = useI18n();
  const { t, nt } = i18n;
  const cards = useCards();
  const renew = useRenewQueue();
  const [open, setOpen] = useState<Loan | null>(null);
  const r = visit.return;
  if (!r) return null;
  const renewable = r.kept.filter((l) => !renewRefusal(l, cards, t) && !renew.renewing(l));
  return (
    <>
      <div className="bag-head">
        <div className="bag-count">
          <Icon name="shopping-bag" size={18} />
          <b>{t("{packed} of {total} in the bag", { packed: r.packed, total: r.total })}</b>
          {r.extra_fees ? <span className="muted small">{t("+ {fees} return fees", { fees: money(r.extra_fees, i18n.lang) })}</span> : null}
        </div>
        <div className="bar" role="progressbar" aria-valuenow={r.percent} aria-valuemin={0} aria-valuemax={100}>
          <span style={{ width: `${r.percent}%` }} />
        </div>
        <p className="hint">{t("Swipe right: into the bag · swipe left: renew")}</p>
      </div>
      {r.loans.length === 0 && r.extra.length === 0 ? <Empty icon="circle-check" title={t("Nothing to return here.")} /> : null}
      {r.loans.length ? (
        <div className="sheet-list">
          {r.loans.map((l) => (
            <LoanRow
              key={l.card + l.key}
              loan={l}
              cards={cards}
              branch={visit.branch}
              renewAdd={renew.add}
              renewing={renew.renewing(l)}
              onOpen={setOpen}
            />
          ))}
        </div>
      ) : null}
      {r.kept.length ? (
        <>
          <Section
            title={`${t("Stays home")} · ${r.kept.length}`}
            right={
              renewable.length ? (
                <button className="btn small primary" onClick={() => renewable.forEach(renew.add)}>
                  {nt("Renew {n}", "Renew {n}", renewable.length)}
                </button>
              ) : null
            }
          />
          <div className="sheet-list">
            {r.kept.map((l) => {
              const res = r.renew_results[l.key];
              return (
                <LoanRow
                  key={l.card + l.key}
                  loan={l}
                  cards={cards}
                  branch={visit.branch}
                  renewAdd={renew.add}
                  renewing={renew.renewing(l)}
                  onOpen={setOpen}
                  extra={res ? <span className={res.ok ? "ok" : "bad"}>{res.message || (res.ok ? t("renewed") : t("refused"))}</span> : null}
                />
              );
            })}
          </div>
        </>
      ) : null}
      {r.extra.length ? (
        <>
          <Section title={`${t("From other libraries")} · ${r.extra.length}`} right={r.fee ? <span className="small">{t("{fee} each", { fee: money(r.fee, i18n.lang) })}</span> : null} />
          <div className="sheet-list">
            {r.extra.map((l) => (
              <LoanRow
                key={l.card + l.key}
                loan={l}
                cards={cards}
                branch={visit.branch}
                renewAdd={renew.add}
                renewing={renew.renewing(l)}
                onOpen={setOpen}
                extra={<span className="muted">{l.library}</span>}
              />
            ))}
          </div>
        </>
      ) : null}
      <ReturnCheckCard branch={visit.branch} />
      <LoanSheet loan={open} cards={cards} onClose={() => setOpen(null)} renewAdd={renew.add} branch={visit.branch} />
    </>
  );
}

type CheckRow = { account: string; key: string; title: string; due_date?: string | null };

/** After returning at the machines: did VÖBB book everything back? (job return_check:
 * one login per card; a second look is scheduled by the server when needed). */
function ReturnCheckCard({ branch }: { branch: string }) {
  const { t, nt, time } = useI18n();
  const qc = useQueryClient();
  const { jobs } = useJobs();
  const { data } = useQuery(returnCheckQuery(branch));
  const start = useMutation<Job, Error, void>({
    mutationFn: () => post<Job>("/visit/return-check", { branch }),
    onSuccess: (job) => {
      qc.setQueryData<Job[]>(jobsKey, (list) => upsertJob(list, job));
      void qc.invalidateQueries({ queryKey: ["visit", branch, "return-check"] });
    },
  });
  const job = data?.job ? (jobs.find((j) => j.id === data.job!.id) ?? data.job) : undefined;
  const running = !!job && isActive(job);
  const r = data?.result as
    | { booked: CheckRow[]; still_on_loan: CheckRow[]; unverified: CheckRow[]; recheck_at?: number | null }
    | null
    | undefined;
  return (
    <section className="check-card">
      <Section title={t("Return check")} />
      <div className="pad">
        {r && !running ? (
          <>
            <p className={r.still_on_loan.length ? "warn" : "ok"}>
              {nt("{n} booked back", "{n} booked back", r.booked.length)}
              {r.still_on_loan.length ? " · " + nt("{n} still on loan", "{n} still on loan", r.still_on_loan.length) : ""}
              {r.unverified.length ? " · " + nt("{n} not verified", "{n} not verified", r.unverified.length) : ""}
            </p>
            {r.still_on_loan.length ? (
              <ul className="check-list">
                {r.still_on_loan.map((row) => (
                  <li key={row.account + row.key}>{row.title}</li>
                ))}
              </ul>
            ) : null}
            {r.recheck_at ? <p className="muted small">{t("VÖBB will be asked again at {time}", { time: time(r.recheck_at) })}</p> : null}
          </>
        ) : (
          <p className="muted small">
            {running ? t("checking ...") : t("Returned everything? Check that VÖBB booked it back.")}
          </p>
        )}
        <button className="btn small" disabled={running || start.isPending} onClick={() => start.mutate()}>
          <Icon name="package-check" size={15} /> {t("Check the return")}
        </button>
      </div>
    </section>
  );
}

function money(euros: number, lang: string): string {
  return new Intl.NumberFormat(lang === "en" ? "en-IE" : lang, { style: "currency", currency: "EUR" }).format(euros);
}

// -------------------------------------------------------------------- find

function FindTab({ visit }: { visit: Visit }) {
  const i18n = useI18n();
  const { t, nt } = i18n;
  const qc = useQueryClient();
  const { jobs } = useJobs();
  const { reader } = useReader();
  const check = useMutation<Job, Error, { branch: string; reader: string }>({ mutationKey: ["check"] });
  const f = visit.find;
  if (!f) return null;
  const live = f.job ? (jobs.find((j) => j.id === f.job!.id) ?? f.job) : undefined;
  const checking = !!live && isActive(live);
  const asOf = f.oldest ? ago(f.oldest, i18n) : null;
  const doCheck = () =>
    check.mutate(
      { branch: visit.branch, reader },
      { onSuccess: () => void qc.invalidateQueries({ queryKey: ["visit", visit.branch] }) },
    );
  const groups: [string, WishAt[], string][] = [
    [t("On the shelf"), f.shelf, "ok"],
    [t("From the stacks (ask at the desk)"), f.magazin, "brand"],
    [t("Lent out"), f.lent, "muted"],
    [t("Not checked yet"), f.unknown, "muted"],
  ];
  return (
    <>
      <div className="find-head">
        <span className="muted small">
          {checking
            ? t("checking ... {done} of {total}", { done: live!.done, total: live!.total })
            : asOf
              ? t("oldest check {ago}", { ago: asOf })
              : t("not checked yet")}
        </span>
        <button className="btn small" onClick={doCheck} disabled={checking || check.isPending}>
          <Icon name="search-check" size={15} /> {t("Check now")}
        </button>
      </div>
      {f.elsewhere ? (
        <p className="muted small pad">{nt("{n} more wish is only in other libraries.", "{n} more wishes are only in other libraries.", f.elsewhere)}</p>
      ) : null}
      {groups.every(([, list]) => !list.length) ? <Empty icon="search-x" title={t("No wishes for this library.")} /> : null}
      {groups.map(([label, list, tone]) =>
        list.length ? (
          <section key={label}>
            <Section title={`${label} · ${list.length}`} tone={tone === "ok" ? "brand" : undefined} />
            <ul className="sheet-list">
              {list.map((w) => (
                <WishRow key={w.item_id} wish={w} branch={visit.branch} canMiss={label === groups[0][0]} />
              ))}
            </ul>
          </section>
        ) : null,
      )}
    </>
  );
}

function ago(ts: number, { t, nt }: ReturnType<typeof useI18n>): string {
  const mins = Math.max(0, Math.round((Date.now() / 1000 - ts) / 60));
  if (mins < 2) return t("just now");
  if (mins < 60) return nt("{n} minute ago", "{n} minutes ago", mins);
  const hours = Math.round(mins / 60);
  if (hours < 24) return nt("{n} hour ago", "{n} hours ago", hours);
  return nt("{n} day ago", "{n} days ago", Math.round(hours / 24));
}

function WishRow({ wish: w, branch, canMiss }: { wish: WishAt; branch: string; canMiss: boolean }) {
  const i18n = useI18n();
  const { t } = i18n;
  const qc = useQueryClient();
  const { reader, readers } = useReader();
  const copy = w.copies.find((c) => c.branch === branch) ?? w.copies[0];
  const miss = useMutation<ShelfMiss, Error, void>({
    mutationFn: () => post<ShelfMiss>("/visit/not-on-shelf", { item_id: w.item_id, branch: copy?.branch ?? branch, reader }),
    onSettled: () => void qc.invalidateQueries({ queryKey: ["visit", branch] }),
  });
  const next = miss.data?.next_branch;
  return (
    <li className={"row" + (w.not_on_shelf ? " dim" : "")}>
      <Link to="/item/$id" params={{ id: w.item_id }} className="row-main">
        <Cover media={w.media} />
        <span className="row-text">
          <span className="row-title">
            {w.title}
            {w.number !== null && w.number !== undefined ? <span className="muted"> · {w.number}</span> : null}
          </span>
          <span className="row-sub">
            {w.author ? <span>{w.author}</span> : null}
            {w.who.length ? <span>{w.who.map((id) => readerName(readers, id)).join(", ")}</span> : null}
            {w.due ? <span className="muted">{t("due {date}", { date: i18n.date(w.due) })}</span> : null}
            {w.checked_at ? <span className="muted">{t("checked {ago}", { ago: ago(w.checked_at, i18n) })}</span> : null}
            {w.returned_recently ? <Stamp tone="warn">{t("returned today, probably on the returns trolley")}</Stamp> : null}
            {w.not_on_shelf ? <Stamp tone="bad">{t("Not on the shelf")}</Stamp> : null}
            {next ? <span className="ok">{t("on the shelf at {branch}", { branch: next })}</span> : null}
            {miss.error ? <span className="bad">{miss.error.message}</span> : null}
          </span>
        </span>
      </Link>
      {canMiss && !w.not_on_shelf ? (
        <button
          className="icon-btn"
          aria-label={t("Not on the shelf")}
          title={t("Not on the shelf")}
          disabled={miss.isPending}
          onClick={() => miss.mutate()}
        >
          <Icon name={miss.isPending ? "loader" : "search-x"} size={16} className={miss.isPending ? "spinning" : ""} />
        </button>
      ) : null}
      {copy?.shelf_mark ? <span className="sig">{copy.shelf_mark}</span> : null}
      {w.url ? (
        <a className="icon-btn" href={w.url} target="_blank" rel="noreferrer" aria-label={t("Open in VÖBB")}>
          <Icon name="external-link" size={16} />
        </a>
      ) : null}
    </li>
  );
}

// ------------------------------------------------------------------ pickup

function PickupTab({ visit }: { visit: Visit }) {
  const i18n = useI18n();
  const { t, nt } = i18n;
  const p = visit.pickup;
  if (!p) return null;
  const nothing = !p.ready.length && !p.ordered.length && !p.waiting_reservations;
  return (
    <>
      {p.ready.map((r) => (
        <div className="pickup-card" key={r.card}>
          <Icon name="package" size={22} />
          <div>
            <b>{r.display_name}</b>
            <p>{nt("{n} reservation is ready", "{n} reservations are ready", r.ready_for_pickup)}</p>
          </div>
          {r.pickup_code ? (
            <span className="pickup-code" aria-label={t("Pickup code")}>
              {r.pickup_code}
            </span>
          ) : null}
        </div>
      ))}
      {p.waiting_reservations ? (
        <p className="muted pad">{nt("{n} reservation is still waiting.", "{n} reservations are still waiting.", p.waiting_reservations)}</p>
      ) : null}
      {p.ordered.length ? (
        <>
          <Section title={`${t("Ordered here")} · ${p.ordered.length}`} />
          <ul className="sheet-list">
            {p.ordered.map((o) => (
              <li className="row" key={o.item_id + o.at}>
                <Cover media={o.media} />
                <span className="row-text">
                  <span className="row-title">{o.title}</span>
                  <span className="row-sub">
                    <span>{i18n.date(new Date(o.at * 1000).toISOString().slice(0, 10))}</span>
                    {o.verified ? <span className="ok">{t("confirmed")}</span> : <span className="muted">{t("not confirmed yet")}</span>}
                  </span>
                </span>
              </li>
            ))}
          </ul>
        </>
      ) : null}
      {nothing ? <Empty icon="package" title={t("Nothing to pick up here.")} /> : null}
    </>
  );
}
