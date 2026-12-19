import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, Navigate, useNavigate, useSearch } from "@tanstack/react-router";
import { useEffect, useState, type ReactNode } from "react";
import { returnCheckQuery, visitQuery } from "../api/queries";
import { post } from "../api/client";
import type { BagVars, KeepVars } from "../api/mutations";
import type { Job, Loan, ShelfMiss, Visit, WishAt } from "../api/types";
import {
  bagged,
  osmUrl,
  sortLoans,
  TRIP_SORTS,
  useStartJob,
  visitMoreQuery,
  visitSitesQuery,
  type Library,
  type TripSort,
  type VisitMore,
} from "../api/visit";
import { readerName, useReader } from "../hooks/reader";
import { upsertJob } from "../jobs/model";
import { jobsKey } from "../jobs/JobsProvider";
import { useRenewQueue } from "../hooks/renew";
import { cardName, useCards } from "../hooks/session";
import { useWide } from "../hooks/wide";
import { useI18n, type I18n } from "../i18n";
import { useJobs } from "../jobs/JobsProvider";
import { isActive } from "../jobs/model";
import { Cover } from "../ui/Cover";
import { Icon } from "../ui/Icon";
import { Empty, Notice, Section, Stamp, TopBar } from "../ui/Page";
import { dueText, LoanRow, LoanSheet } from "./loanParts";
import "../styles/visit.css";

export type VisitTab = "return" | "find" | "pickup";
export type VisitSearch = { branch?: string; tab?: VisitTab };
const LAST = "voebb-visit-branch";
const SORT = "voebb-trip-sort";
const VISIT_CHECKS = 40; // viewmodels.VISIT_CHECKS
const DESK_NOTE =
  "Without the service desk you can borrow and return at the machines, but not: board and console games, Tonies, laptops and other special items; making or renewing library cards; paying fees.";

export function validateVisitSearch(s: Record<string, unknown>): VisitSearch {
  const tab = s.tab === "find" || s.tab === "pickup" || s.tab === "return" ? s.tab : undefined;
  return { branch: typeof s.branch === "string" && s.branch ? s.branch : undefined, tab };
}

export function VisitPage() {
  const search = useSearch({ strict: false }) as VisitSearch;
  const branch = search.branch ?? "";
  const last = localStorage.getItem(LAST);
  // a tab without a library (the old /web/pickup, /web/trip?tab=find): the last library
  if (!branch && search.tab && last) return <Navigate to="/visit" search={{ branch: last, tab: search.tab }} replace />;
  if (!branch) return <ChooseLibrary />;
  return <SiteVisit branch={branch} tab={search.tab ?? "return"} />;
}

/** The old /web/pickup ("In the library") is the Find tab of the last visit now. */
export function PickupRedirect() {
  return <Navigate to="/visit" search={{ tab: "find" }} replace />;
}

function money(euros: number, lang: string): string {
  return new Intl.NumberFormat(lang === "en" ? "en-IE" : lang, { style: "currency", currency: "EUR" }).format(euros);
}

/** "Open until 19:00 · Today 10:00–19:00 (no service desk)" */
function OpenLine({ lib, withToday = true }: { lib: Library; withToday?: boolean }) {
  const { t } = useI18n();
  if (!lib.open_state) return null;
  return (
    <span className={"vs-open " + (lib.open_now ? "ok" : "bad")}>
      <span className={"dot " + (lib.open_now ? "ok" : "bad")} />
      <b>{lib.open_state}</b>
      {withToday && lib.today ? (
        <>
          {" · "}
          {t("Today")} {lib.today}
          {lib.desk ? (
            <span
              className={"vs-desk" + (lib.no_desk ? " warn" : "")}
              title={t(
                "Service desk hours. Outside them the library is open for self-service with your library card: no games, Tonies or special items, no card renewals, no fees.",
              )}
            >
              {" "}({lib.desk})
            </span>
          ) : null}
        </>
      ) : null}
    </span>
  );
}

// ------------------------------------------------------------- choose a library

/** The first screen: where are you going? Sites with loans or favourites, nearest first. */
function ChooseLibrary() {
  const i18n = useI18n();
  const { t, nt } = i18n;
  const { reader } = useReader();
  const { data, isPending, error } = useQuery(visitSitesQuery(reader));
  const last = localStorage.getItem(LAST);
  const sites = data?.sites ?? [];
  return (
    <div className="vs-choose">
      <TopBar title={t("Visit a library")} icon="map-pin" />
      <p className="lead pad vs-ph">{t("Which library are you going to?")}</p>
      <p className="lead pad vs-dk muted">
        {t("Pick the library you are going to: what to return there, which wishlist titles are on its shelves, and what is waiting for pickup.")}
      </p>
      {error && !data ? <Notice tone="bad">{error.message}</Notice> : null}
      {isPending && !data ? <div className="skeleton" style={{ height: 180, margin: 16 }} /> : null}
      <ul className="sheet-list vs-sites">
        {sites.map((s) => (
          <li key={s.branch}>
            <Link to="/visit" search={{ branch: s.branch }} className="row vs-site" onClick={() => localStorage.setItem(LAST, s.branch)}>
              <Icon name="building-2" size={20} className="row-icon" />
              <span className="row-text">
                <span className="row-title vs-site-name">
                  {s.title}
                  {s.fav ? <Icon name="star" size={15} className="vs-fav" /> : null}
                  {s.branch === last ? <span className="muted small vs-last"> · {t("last time")}</span> : null}
                </span>
                <OpenLine lib={s} />
                <span className="row-sub vs-chips">
                  {s.loans ? (
                    <span className="vs-chip">
                      <Icon name="undo-2" size={13} /> {nt("{n} to return", "{n} to return", s.loans)}
                    </span>
                  ) : null}
                  {s.shelf ? (
                    <span className="vs-chip ok">
                      <Icon name="search" size={13} /> {nt("{n} wish on the shelf", "{n} wishes on the shelf", s.shelf)}
                    </span>
                  ) : null}
                  {s.overdue ? (
                    <span className="vs-chip bad">
                      <Icon name="triangle-alert" size={13} /> {nt("{n} overdue", "{n} overdue", s.overdue)}
                    </span>
                  ) : null}
                  {s.km !== null && s.km !== undefined ? <span className="vs-km">{s.km.toFixed(1)} km</span> : null}
                </span>
                {s.service || !s.loans ? (
                  <span className="muted small vs-foot">
                    {s.service}
                    {!s.loans
                      ? (s.service ? " · " : "") +
                        t("Nothing borrowed here · return fee {fee} per item from other libraries", {
                          fee: money(data?.fee ?? 1, i18n.lang),
                        })
                      : null}
                  </span>
                ) : null}
              </span>
              <Icon name="chevron-right" size={18} className="muted vs-chev" />
            </Link>
          </li>
        ))}
      </ul>
      {data && !sites.length ? <Empty icon="map-pin" title={t("No loans and no favourite libraries yet.")} /> : null}
      {/* a plain link: /libraries is another area's route (the sidebar links it too) */}
      <a href="/app/libraries" className="vs-all">
        <Icon name="map" size={18} />
        <span className="row-text">
          <b>{t("All libraries by distance")}</b>
          <span className="muted small">{t("Opening hours, service desk times and the way there")}</span>
        </span>
        <span className="btn small">{t("Show")}</span>
      </a>
      <Notice>{t(DESK_NOTE)}</Notice>
    </div>
  );
}

// ------------------------------------------------------------------ the visit

function SiteVisit({ branch, tab }: { branch: string; tab: VisitTab }) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const { reader } = useReader();
  const { data, error } = useQuery(visitQuery(branch, reader));
  const more = useQuery(visitMoreQuery(branch, reader)).data;
  useEffect(() => localStorage.setItem(LAST, branch), [branch]);
  const setTab = (next: VisitTab) => void navigate({ to: "/visit", search: { branch, tab: next }, replace: true });
  const counts = {
    return: data?.return ? data.return.loans.length : undefined,
    find: data?.find ? data.find.shelf.length : undefined,
    pickup: data?.pickup ? data.pickup.ready.reduce((n, r) => n + r.ready_for_pickup, 0) + (more?.orders.length ?? 0) : undefined,
  };
  const lib = more?.library;
  const title = lib?.title ?? data?.site ?? branch;
  return (
    <div className="vs-visit">
      <TopBar
        title={
          <span className="vs-pick">
            {title}
            {more?.choices.length ? <Icon name="chevron-down" size={18} className="muted" /> : null}
            {more?.choices.length ? (
              <select
                aria-label={t("Library")}
                value={branch}
                onChange={(e) =>
                  void navigate({ to: "/visit", search: e.target.value ? { branch: e.target.value, tab } : {} })
                }
              >
                {more.choices.map((c) => (
                  <option key={c.branch} value={c.branch}>
                    {(c.fav ? "★ " : "") + c.label}
                  </option>
                ))}
                {!more.choices.some((c) => c.branch === branch) ? <option value={branch}>{title}</option> : null}
                <option value="">{t("Other library…")}</option>
              </select>
            ) : null}
          </span>
        }
        icon="building-2"
        sub={
          lib ? (
            <span className="vs-sub">
              <OpenLine lib={lib} />
              {lib.address && lib.lat && lib.lon ? (
                <span className="vs-addr">
                  {" · "}
                  <a href={osmUrl(lib.lat, lib.lon)} target="_blank" rel="noopener noreferrer">
                    {lib.address}
                  </a>
                </span>
              ) : null}
            </span>
          ) : undefined
        }
      >
        <Link to="/visit" search={{}} className="btn small vs-ph" aria-label={t("Choose library")}>
          {t("Change")}
        </Link>
      </TopBar>
      <div className="segmented vs-tabs" role="tablist">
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
      {data && tab === "return" ? <ReturnTab visit={data} more={more} /> : null}
      {data && tab === "find" ? <FindTab visit={data} more={more} /> : null}
      {data && tab === "pickup" ? <PickupTab visit={data} more={more} onFind={() => setTab("find")} /> : null}
    </div>
  );
}

/** Notes under the bag: the library's notice, the service desk, expired cards. */
function Notes({ more }: { more?: VisitMore }) {
  const { t, nt } = useI18n();
  if (!more) return null;
  const lib = more.library;
  const notes: ReactNode[] = [];
  if (lib.notice)
    notes.push(
      <details className="vs-note" key="notice">
        <summary>
          <Icon name="info" size={14} />
          <span className="vs-nt">{lib.notice}</span>
        </summary>
      </details>,
    );
  if (lib.service && !lib.service_now && lib.open_now)
    notes.push(
      <details className="vs-note" key="desk">
        <summary>
          <Icon name="info" size={14} />
          <span className="vs-nt">
            <b className="warn">{lib.service}</b>
          </span>
        </summary>
        <p>{t(DESK_NOTE)}</p>
      </details>,
    );
  if (more.service_loans.length && !lib.service_now)
    notes.push(
      <details className="vs-note warn" key="service">
        <summary>
          <Icon name="triangle-alert" size={14} />
          <span className="vs-nt">
            {nt("{n} item to return needs the service desk:", "{n} items to return need the service desk:", more.service_loans.length)}{" "}
            {more.service_loans.map((title, i) => (
              <span key={i}>
                <b>{title}</b>
                {i < more.service_loans.length - 1 ? ", " : ""}
              </span>
            ))}
          </span>
        </summary>
      </details>,
    );
  if (more.expired_cards.length && lib.service)
    notes.push(
      <p className="vs-note bad" key="expired">
        <Icon name="ticket" size={14} />
        <span className="vs-nt">{t("Expired card ({people}): renewing it needs the service desk.", { people: more.expired_cards.join(", ") })}</span>
      </p>,
    );
  return notes.length ? <div className="vs-notes">{notes}</div> : null;
}

// ------------------------------------------------------------------ return

function useSort(): [TripSort, (s: TripSort) => void] {
  const stored = localStorage.getItem(SORT) as TripSort | null;
  const [sort, set] = useState<TripSort>(stored && TRIP_SORTS.includes(stored) ? stored : "shelf");
  return [
    sort,
    (s) => {
      localStorage.setItem(SORT, s);
      set(s);
    },
  ];
}

function SortSelect({ sort, onSort }: { sort: TripSort; onSort: (s: TripSort) => void }) {
  const { t } = useI18n();
  const labels: Record<TripSort, string> = {
    shelf: t("Shelf mark"),
    title: t("Title"),
    author: t("Author"),
    due: t("Due date"),
    card: t("Card"),
  };
  return (
    <select className="vs-sort" aria-label={t("Sort")} value={sort} onChange={(e) => onSort(e.target.value as TripSort)}>
      {TRIP_SORTS.map((k) => (
        <option key={k} value={k}>
          {labels[k]}
        </option>
      ))}
    </select>
  );
}

/** The Return tab's lists from the two queries: the bag state of /visit wins (it moves at
 * once on a tap), the other libraries' loans come from /visit/more. */
function useReturnLists(visit: Visit, more?: VisitMore) {
  const r = visit.return!;
  const bag = new Set(r.bag);
  const mark = (l: Loan): Loan => ({ ...l, in_bag: bag.has(l.key) ? visit.branch : null });
  const seen = new Set<string>();
  const other: Loan[] = [];
  for (const l of [...r.extra, ...(more?.other ?? [])]) {
    if (seen.has(l.card + l.key)) continue;
    seen.add(l.card + l.key);
    other.push(mark(l));
  }
  const here = r.loans.map(mark);
  return { r, here, other, bag, inBag: bagged([...here, ...other], r.bag) };
}

function ReturnTab({ visit, more }: { visit: Visit; more?: VisitMore }) {
  const wide = useWide();
  if (!visit.return) return null;
  return wide ? <DeskReturn visit={visit} more={more} /> : <PhoneReturn visit={visit} more={more} />;
}

function RenewAll({ branch, n }: { branch: string; n: number }) {
  const { nt } = useI18n();
  const { jobs } = useJobs();
  const start = useStartJob<{ branch: string }>("/visit/renew");
  const running = jobs.some((j) => j.kind === "renew" && j.args?.branch === branch && isActive(j));
  return (
    <button className="btn small primary" disabled={running || start.isPending} onClick={() => start.mutate({ branch })}>
      <Icon name={running ? "loader" : "refresh-ccw"} size={15} className={running ? "spinning" : ""} />{" "}
      {nt("Renew {n} item", "Renew all {n} items", n)}
    </button>
  );
}

/** Phones: the binding design - one list to swipe, in the bag marked in place. */
function PhoneReturn({ visit, more }: { visit: Visit; more?: VisitMore }) {
  const i18n = useI18n();
  const { t } = i18n;
  const cards = useCards();
  const renew = useRenewQueue();
  const bagMut = useMutation<unknown, Error, BagVars>({ mutationKey: ["bag"] });
  const [open, setOpen] = useState<Loan | null>(null);
  const [sort, setSort] = useSort();
  const { r, here, other } = useReturnLists(visit, more);
  const service = new Set(more?.needs_service ?? []);
  const fee = more?.fee ?? r.fee;
  const extra = (l: Loan) => <LoanExtra loan={l} service={service.has(l.key)} result={r.renew_results[l.key]} />;
  return (
    <>
      <div className="bag-head">
        <div className="bag-count">
          <Icon name="shopping-bag" size={18} />
          <b>{t("{packed} of {total} in the bag", { packed: r.packed, total: r.total })}</b>
          {r.extra_fees ? <span className="muted small">{t("+ {fees} return fees", { fees: money(r.extra_fees, i18n.lang) })}</span> : null}
          {r.bag.length ? (
            <button className="btn small vs-clear" onClick={() => bagMut.mutate({ branch: visit.branch, key: "", put: "", clear: true })}>
              {t("Empty the bag")}
            </button>
          ) : null}
        </div>
        <div className="bar" role="progressbar" aria-valuenow={r.percent} aria-valuemin={0} aria-valuemax={100}>
          <span style={{ width: `${r.percent}%` }} />
        </div>
        <p className="hint">{t("Swipe right: into the bag · swipe left: renew")}</p>
      </div>
      <Notes more={more} />
      {here.length === 0 && other.length === 0 ? <Empty icon="circle-check" title={t("Nothing to return here.")} /> : null}
      {here.length ? (
        <>
          <Section title={`${t("To return")} · ${here.length}`} right={<SortSelect sort={sort} onSort={setSort} />} />
          <div className="sheet-list">
            {sortLoans(here, sort, (c) => cardName(cards, c)).map((l) => (
              <LoanRow
                key={l.card + l.key}
                loan={l}
                cards={cards}
                branch={visit.branch}
                renewAdd={renew.add}
                renewing={renew.renewing(l)}
                onOpen={setOpen}
                extra={extra(l)}
              />
            ))}
          </div>
        </>
      ) : null}
      <KeptSection visit={visit} more={more} onOpen={setOpen} />
      {other.length ? (
        <>
          <Section
            title={`${t("Borrowed at other libraries")} · ${other.length}`}
            right={<span className="small warn">{t("+{fee} each here", { fee: money(fee, i18n.lang) })}</span>}
          />
          <div className="sheet-list">
            {other.map((l) => (
              <LoanRow
                key={l.card + l.key}
                loan={l}
                cards={cards}
                branch={visit.branch}
                renewAdd={renew.add}
                renewing={renew.renewing(l)}
                onOpen={setOpen}
                extra={
                  <span className="warn">
                    {t("from {library}", { library: shortName(more, l.library) })}
                    {service.has(l.key) ? " · " + t("needs the service desk") : ""}
                  </span>
                }
              />
            ))}
          </div>
          <p className="muted small pad">
            {t("You can return these here too, but VÖBB charges a return-transport fee of {fee} per item returned at a library it does not belong to.", {
              fee: money(fee, i18n.lang),
            })}
          </p>
        </>
      ) : null}
      <ReturnCheckCard branch={visit.branch} />
      <LoanSheet loan={open} cards={cards} onClose={() => setOpen(null)} renewAdd={renew.add} branch={visit.branch} />
    </>
  );
}

function KeptSection({ visit, more, onOpen }: { visit: Visit; more?: VisitMore; onOpen: (l: Loan) => void }) {
  const { t } = useI18n();
  const cards = useCards();
  const renew = useRenewQueue();
  const r = visit.return!;
  if (!r.kept.length) return null;
  const pending = r.kept.filter((l) => !r.renew_results[l.key]?.ok).length;
  return (
    <>
      <Section
        title={`${t("Stays home")} · ${r.kept.length}`}
        right={pending && (more?.renew_pending ?? pending) ? <RenewAll branch={visit.branch} n={pending} /> : null}
      />
      <div className="sheet-list">
        {r.kept.map((l) => (
          <LoanRow
            key={l.card + l.key}
            loan={l}
            cards={cards}
            branch={visit.branch}
            renewAdd={renew.add}
            renewing={renew.renewing(l)}
            onOpen={onOpen}
            extra={<KeptState loan={l} result={r.renew_results[l.key]} expired={expiredCard(visit, l.card)} />}
          />
        ))}
      </div>
      <p className="muted small pad">{t("What cannot be renewed goes back to the list - then it has to go into the bag.")}</p>
    </>
  );
}

type RenewResult = { ok: boolean; message: string };

function KeptState({ loan, result, expired }: { loan: Loan; result?: RenewResult; expired: boolean }) {
  const i18n = useI18n();
  const { t } = i18n;
  const cards = useCards();
  return (
    <>
      {result?.ok ? (
        <Stamp tone="ok">{t("Renewed · {date}", { date: i18n.date(loan.due_date) })}</Stamp>
      ) : (
        <span className="muted">{t("not renewed yet")}</span>
      )}
      {expired && !result?.ok ? (
        <span className="bad">{t("{name}'s card expired - pack it", { name: cardName(cards, loan.card) })}</span>
      ) : null}
    </>
  );
}

/** Shelf mark, service desk and a refused renewal on a row to pack. */
function LoanExtra({ loan, service, result }: { loan: Loan; service: boolean; result?: RenewResult }) {
  const { t } = useI18n();
  return (
    <>
      {loan.shelf_mark ? (
        <span className="sig" title={t("Shelf mark (on the spine)")}>
          {loan.shelf_mark}
        </span>
      ) : null}
      {result && !result.ok && !loan.renewal_blocked ? <Stamp tone="bad">{t("Can't renew")}</Stamp> : null}
      {service ? <span className="warn">{t("service desk")}</span> : null}
      {result && !result.ok ? (
        <span className="warn vs-failed">
          {t("Not renewed - pack it.")} {result.message ? <span className="muted">{result.message}</span> : null}
        </span>
      ) : null}
    </>
  );
}

function expiredCard(visit: Visit, card: string): boolean {
  return !!visit.cards?.find((c) => c.name === card)?.card_expired;
}

/** "Heinrich-Böll" for "Pankow: Heinrich-Böll-Bibliothek" (the server's short names). */
function shortName(more: VisitMore | undefined, branch: string): string {
  return more?.short_names[branch] ?? branch.replace(/^[^:]+:\s*/, "");
}

/** Desktop: like the old page - still to pack on the left, the bag and what stays home on
 * the right; every action is a button on the row. */
function DeskReturn({ visit, more }: { visit: Visit; more?: VisitMore }) {
  const i18n = useI18n();
  const { t, nt } = i18n;
  const cards = useCards();
  const bagMut = useMutation<unknown, Error, BagVars>({ mutationKey: ["bag"] });
  const keepMut = useMutation<unknown, Error, KeepVars>({ mutationKey: ["keep"] });
  const [sort, setSort] = useSort();
  const { r, here, other, bag, inBag } = useReturnLists(visit, more);
  const service = new Set(more?.needs_service ?? []);
  const fee = more?.fee ?? r.fee;
  const many = Object.keys(cards).length > 1;
  const toPack = sortLoans(
    here.filter((l) => !bag.has(l.key)),
    sort,
    (c) => cardName(cards, c),
  );
  const otherLeft = other.filter((l) => !bag.has(l.key));
  const put = (l: Loan, inside: boolean) => bagMut.mutate({ branch: visit.branch, key: l.key, put: inside ? "in" : "out" });
  const keep = (l: Loan, stay: boolean) => keepMut.mutate({ branch: visit.branch, key: l.key, put: stay ? "in" : "out" });
  const pending = r.kept.filter((l) => !r.renew_results[l.key]?.ok).length;
  const whoDue = (l: Loan) => {
    const due = dueText(l, i18n);
    return (
      <>
        {many ? <span>{cardName(cards, l.card)}</span> : null}
        {l.due_date ? <span className={due.tone}>{t("due {date}", { date: i18n.date(l.due_date) })}</span> : null}
      </>
    );
  };
  return (
    <>
      <div className="vs-bagbar">
        <span className={"vs-badge" + (r.total && r.packed === r.total ? " done" : r.packed ? " some" : "")}>
          <span className="vs-bag-icon">
            <Icon name="shopping-bag" size={17} />
          </span>
          <b>{r.packed}</b>
          <span className="muted">/{r.total}</span> <span className="muted">{t("in the bag")}</span>
        </span>
        {r.kept.length ? (
          <span className="vs-badge">
            <Icon name="house" size={16} /> <b>{r.kept.length}</b>{" "}
            <span className="muted">{nt("stays home", "stay home", r.kept.length)}</span>
            {pending ? <span className="vs-pending" title={t("not renewed yet")} /> : null}
          </span>
        ) : null}
        {r.extra_fees ? <span className="vs-chip warn">{t("+ {fees} return fees", { fees: money(r.extra_fees, i18n.lang) })}</span> : null}
        <span className="grow" />
        {r.bag.length ? (
          <button className="btn small" onClick={() => bagMut.mutate({ branch: visit.branch, key: "", put: "", clear: true })}>
            {t("Empty the bag")}
          </button>
        ) : null}
      </div>
      <Notes more={more} />
      <div className="vs-cols">
        <section className="vs-card">
          <div className="vs-head">
            <span className="sec-label">
              <Icon name="package" size={13} /> {t("Still to pack")} · {toPack.length}
            </span>
            <SortSelect sort={sort} onSort={setSort} />
          </div>
          <ul className="vs-rows">
            {toPack.map((l) => {
              const res = r.renew_results[l.key];
              const blocked = l.renewal_blocked || (res && !res.ok);
              return (
                <li key={l.card + l.key} className="vs-row">
                  <Cover cover={l.cover} media={l.media_type} />
                  <span className="row-text">
                    <span className="row-title">{l.title}</span>
                    <span className="row-sub">
                      {l.shelf_mark ? (
                        <span className="sig" title={t("Shelf mark (on the spine)")}>
                          {l.shelf_mark}
                        </span>
                      ) : null}
                      {whoDue(l)}
                      {blocked ? <Stamp tone="bad">{t("Can't renew")}</Stamp> : null}
                      {service.has(l.key) ? <span className="warn">{t("service desk")}</span> : null}
                    </span>
                    {res && !res.ok ? (
                      <span className="warn small vs-failed">
                        {t("Not renewed - pack it.")} {res.message ? <span className="muted">{res.message}</span> : null}
                      </span>
                    ) : null}
                  </span>
                  {l.barcode && !blocked ? (
                    <button
                      className="tick vs-keep"
                      title={t("Keep it at home and renew it")}
                      aria-label={t("Keep it at home and renew it")}
                      onClick={() => keep(l, true)}
                    >
                      <Icon name="house" size={17} />
                    </button>
                  ) : null}
                  <button className="tick vs-tick" title={t("Into the bag")} aria-label={t("Into the bag")} onClick={() => put(l, true)}>
                    <Icon name="check" size={18} strokeWidth={2.6} />
                  </button>
                </li>
              );
            })}
          </ul>
          {here.length && !toPack.length ? (
            <div className="vs-empty">
              <Stamp tone="ok">{t("All packed")}</Stamp>
              <p>{t("Everything is in the bag.")}</p>
            </div>
          ) : null}
          {!here.length ? <p className="vs-empty muted">{t("Nothing was borrowed here.")}</p> : null}
          {other.length ? (
            <>
              <div className="vs-subhead">
                <span className="sec-label">
                  <Icon name="map-pin" size={13} /> {t("Borrowed at other libraries")} · {other.length}
                </span>
                <span className="warn small">{t("+{fee} each here", { fee: money(fee, i18n.lang) })}</span>
              </div>
              <ul className="vs-rows">
                {otherLeft.map((l) => (
                  <li key={l.card + l.key} className="vs-row">
                    <Cover cover={l.cover} media={l.media_type} />
                    <span className="row-text">
                      <span className="row-title">{l.title}</span>
                      <span className="row-sub">{whoDue(l)}</span>
                      <span className="warn small">
                        {t("from {library}", { library: shortName(more, l.library) })}
                        {service.has(l.key) ? " · " + t("needs the service desk") : ""}
                      </span>
                    </span>
                    <button
                      className="tick vs-tick"
                      title={`${t("Add to bag")} · +${money(fee, i18n.lang)}`}
                      aria-label={`${t("Add to bag")} · +${money(fee, i18n.lang)}`}
                      onClick={() => put(l, true)}
                    >
                      <Icon name="check" size={18} strokeWidth={2.6} />
                    </button>
                  </li>
                ))}
              </ul>
              <p className="muted small vs-note-text">
                {t("You can return these here too, but VÖBB charges a return-transport fee of {fee} per item returned at a library it does not belong to.", {
                  fee: money(fee, i18n.lang),
                })}
              </p>
            </>
          ) : null}
        </section>

        <div className="vs-side">
          <section className="vs-card" aria-label={t("In the bag")}>
            <div className="vs-head">
              <span className="sec-label">
                <Icon name="shopping-bag" size={13} /> {t("In the bag")} · {inBag.length}
              </span>
            </div>
            <ul className="vs-rows">
              {inBag.map((l) => (
                <li key={l.card + l.key} className="vs-row">
                  <Cover cover={l.cover} media={l.media_type} />
                  <span className="row-text">
                    <span className="row-title">{l.title}</span>
                    <span className="row-sub">
                      {whoDue(l)}
                      {!other.every((o) => o.key !== l.key) ? <span className="warn">+{money(fee, i18n.lang)}</span> : null}
                    </span>
                  </span>
                  <Stamp tone="brand" tilt={1}>
                    {t("In the bag")}
                  </Stamp>
                  <button
                    className="tick on vs-tick"
                    title={t("Take out of the bag")}
                    aria-label={t("Take out of the bag")}
                    onClick={() => put(l, false)}
                  >
                    <Icon name="check" size={18} strokeWidth={2.6} />
                  </button>
                </li>
              ))}
            </ul>
            {!inBag.length ? <p className="vs-empty muted">{t("The bag is empty. Tap ✓ to pack.")}</p> : null}
          </section>

          {r.kept.length ? (
            <section className="vs-card" aria-label={t("Stays home")}>
              <div className="vs-head">
                <span className="sec-label">
                  <Icon name="house" size={13} /> {t("Stays home")} · {r.kept.length}
                </span>
                <span className="muted small">{t("Renew these instead of returning them")}</span>
              </div>
              <ul className="vs-rows">
                {r.kept.map((l) => {
                  const res = r.renew_results[l.key];
                  return (
                    <li key={l.card + l.key} className={"vs-row" + (res?.ok ? " renewed" : "")}>
                      <Cover cover={l.cover} media={l.media_type} />
                      <span className="row-text">
                        <span className="row-title">{l.title}</span>
                        <span className="row-sub">
                          {whoDue(l)}
                          <KeptState loan={l} result={res} expired={expiredCard(visit, l.card)} />
                        </span>
                      </span>
                      <button
                        className="tick vs-keep"
                        title={t("Return it after all")}
                        aria-label={t("Return it after all")}
                        onClick={() => keep(l, false)}
                      >
                        <Icon name="undo-2" size={17} />
                      </button>
                    </li>
                  );
                })}
              </ul>
              <div className="vs-keepfoot">
                <span className="muted small">{t("What cannot be renewed goes back to the list - then it has to go into the bag.")}</span>
                {pending ? <RenewAll branch={visit.branch} n={pending} /> : null}
              </div>
            </section>
          ) : here.length ? (
            <p className="muted small vs-hint">
              <Icon name="house" size={13} /> {t("Want to keep something? Tap the house on its row, then renew them all here in one go.")}
            </p>
          ) : null}
          <ReturnCheckCard branch={visit.branch} />
        </div>
      </div>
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
    <section className="check-card vs-check">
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

// -------------------------------------------------------------------- find

function FindTab({ visit, more }: { visit: Visit; more?: VisitMore }) {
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
  const doCheck = () =>
    check.mutate(
      { branch: visit.branch, reader },
      { onSuccess: () => void qc.invalidateQueries({ queryKey: ["visit", visit.branch] }) },
    );
  const many = (visit.cards?.length ?? 0) > 1;
  const groups: [string, string, WishAt[], "shelf" | "magazin" | "lent" | "unknown", string?][] = [
    [t("On the shelf"), "circle-check", f.shelf, "shelf", t("Open shelves (Freihand): take them yourself. Sorted by shelf mark - find the shelf, then the book.")],
    [t("In the Magazin"), "package", f.magazin, "magazin", t('Closed stacks: order them to the pickup shelf ("Bereitstellung") before you go - free of charge.')],
    [t("Lent at the moment"), "hourglass", f.lent, "lent"],
    [t("Not checked yet"), "search", f.unknown, "unknown"],
  ];
  return (
    <>
      <div className="find-head vs-findhead">
        <span className="muted small">
          {checking ? (
            <b className="brand">{t("Checking {done} of {total}…", { done: live!.done, total: live!.total })}</b>
          ) : (
            <>
              {live?.finished_at ? (
                <>
                  {t("Checked {ago}.", { ago: ago(live.finished_at, i18n) })}
                  {live.error ? <span className="warn"> {live.error}</span> : null}{" "}
                </>
              ) : f.oldest ? (
                t("Oldest check: {ago}.", { ago: ago(f.oldest, i18n) }) + " "
              ) : null}
              {t("Checked once a day by itself.")}
            </>
          )}
        </span>
        <button
          className="btn small"
          onClick={doCheck}
          disabled={checking || check.isPending}
          title={t("About 2 VÖBB requests per title, at most {n} titles", { n: VISIT_CHECKS })}
        >
          <Icon name="search-check" size={15} /> {t("Check now")}
        </button>
      </div>
      {checking && live!.total ? (
        <div className="bar vs-meter">
          <span style={{ width: `${Math.round((100 * live!.done) / live!.total)}%` }} />
        </div>
      ) : null}
      {groups.map(([label, icon, list, kind, note]) =>
        list.length || kind === "shelf" ? (
          <section key={kind} className="vs-findgroup" id={kind}>
            <Section
              title={
                <>
                  <Icon name={icon} size={12} /> {label} · {list.length}
                </>
              }
              tone={kind === "shelf" ? "brand" : undefined}
            />
            {list.length && note ? <p className="muted small vs-note-text">{note}</p> : null}
            {list.length ? (
              <ul className="sheet-list">
                {list.map((w) => (
                  <WishRow key={w.item_id} wish={w} branch={visit.branch} kind={kind} many={many} sections={more?.sections ?? {}} />
                ))}
              </ul>
            ) : (
              <p className="vs-empty muted">{t("No wishlist title is on an open shelf here (as of the last check).")}</p>
            )}
          </section>
        ) : null,
      )}
      {f.unknown.length || f.elsewhere ? (
        <p className="muted small pad vs-findfoot">
          {f.unknown.length
            ? nt(
                "{n} title was never checked - Check now asks VÖBB.",
                "{n} titles were never checked - Check now asks VÖBB.",
                f.unknown.length,
              ) + " "
            : null}
          {f.elsewhere ? nt("{n} title has no copy here.", "{n} titles have no copy here.", f.elsewhere) + " " : null}
          <Link to="/wishlist">{t("Wishlist")}</Link>
        </p>
      ) : null}
    </>
  );
}

function ago(ts: number, { t, nt }: I18n): string {
  const mins = Math.max(0, Math.round((Date.now() / 1000 - ts) / 60));
  if (mins < 2) return t("just now");
  if (mins < 60) return nt("{n} minute ago", "{n} minutes ago", mins);
  const hours = Math.round(mins / 60);
  if (hours < 48) return nt("{n} hour ago", "{n} hours ago", hours);
  return nt("{n} day ago", "{n} days ago", Math.round(hours / 24));
}

function WishRow({
  wish: w,
  branch,
  kind,
  many,
  sections,
}: {
  wish: WishAt;
  branch: string;
  kind: "shelf" | "magazin" | "lent" | "unknown";
  many: boolean;
  sections: Record<string, string>;
}) {
  const i18n = useI18n();
  const { t, nt } = i18n;
  const qc = useQueryClient();
  const { reader, readers } = useReader();
  const copy = w.copies.find((c) => c.branch === branch) ?? w.copies[0];
  const miss = useMutation<ShelfMiss, Error, void>({
    mutationFn: () => post<ShelfMiss>("/visit/not-on-shelf", { item_id: w.item_id, branch: copy?.branch ?? branch, reader }),
    onSettled: () => void qc.invalidateQueries({ queryKey: ["visit", branch] }),
  });
  const next = miss.data?.next_branch;
  const section = copy ? sections[copy.branch] : "";
  return (
    <li className={"row vs-wish is-" + kind + (w.not_on_shelf ? " dim" : "")}>
      <Cover media={w.media} cover={w.isbn || null} />
      <span className="row-text">
        <span className="vs-where">
          {copy?.shelf_mark ? <span className="sig big">{copy.shelf_mark}</span> : null}
          {section ? <span className="vs-section">{section}</span> : null}
          {kind === "magazin" && copy?.location ? <span className="muted small">{copy.location}</span> : null}
          {many && w.who.length ? <span className="muted small">{w.who.map((id) => readerName(readers, id)).join(", ")}</span> : null}
        </span>
        <Link to="/item/$id" params={{ id: w.item_id }} className="row-title stretch">
          {w.title || w.item_id}
        </Link>
        {w.series ? (
          <Link to="/series" search={{ name: w.series, author: w.author || undefined }} className="series-tag">
            <Icon name="library-big" size={12} /> {w.series}
            {w.number !== null && w.number !== undefined ? <b> {t("vol. {n}", { n: w.number })}</b> : null}
          </Link>
        ) : null}
        <span className="row-sub">
          {w.author ? <span>{w.author}</span> : null}
          {kind === "lent" ? <span>{w.due ? t("lent until {date}", { date: i18n.date(w.due) }) : t("lent")}</span> : null}
          {w.copies.length > 1 && kind !== "lent" ? <span>{nt("{n} copy", "{n} copies", w.copies.length)}</span> : null}
          {w.checked_at ? <span className="muted">{t("checked {ago}", { ago: ago(w.checked_at, i18n) })}</span> : null}
          {w.returned_recently ? <Stamp tone="warn">{t("returned today, probably on the returns trolley")}</Stamp> : null}
          {w.not_on_shelf ? <Stamp tone="bad">{t("Not on the shelf")}</Stamp> : null}
          {next ? <span className="ok">{t("on the shelf at {branch}", { branch: next })}</span> : null}
          {miss.error ? <span className="bad">{miss.error.message}</span> : null}
        </span>
      </span>
      {kind === "magazin" ? (
        <Link
          to="/order"
          search={{ item_id: w.item_id, account: w.who[0] ?? "", branch, next: "find" }}
          className="btn small soft vs-order"
          title={t("Order · free")}
        >
          <Icon name="package" size={14} /> <span className="vs-order-lbl">{t("Order · free")}</span>
        </Link>
      ) : null}
      {kind === "shelf" && !w.not_on_shelf ? (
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
      {w.url ? (
        <a className="icon-btn" href={w.url} target="_blank" rel="noreferrer" aria-label={t("Open in VÖBB")}>
          <Icon name="external-link" size={16} />
        </a>
      ) : null}
    </li>
  );
}

// ------------------------------------------------------------------ pickup

/** VÖBB gives one pickup code per card and only counts what is ready. */
function PickupTab({ visit, more, onFind }: { visit: Visit; more?: VisitMore; onFind: () => void }) {
  const i18n = useI18n();
  const { t, nt } = i18n;
  const p = visit.pickup;
  if (!p) return null;
  const orders = more?.orders ?? [];
  const nReady = p.ready.reduce((n, r) => n + r.ready_for_pickup, 0);
  const nConfirmed = orders.filter((o) => o.verified).length;
  const expired = new Set((visit.cards ?? []).filter((c) => c.card_expired).map((c) => c.name));
  const title = more?.library.title ?? visit.site;
  const when = (at: number) => {
    const d = new Date(at * 1000);
    const today = new Date().toDateString() === d.toDateString();
    return today ? i18n.time(at) : `${i18n.date(d.toISOString())} ${i18n.time(at)}`;
  };
  if (!p.ready.length && !orders.length)
    return (
      <div className="vs-pickup-empty">
        <Stamp tone="ink">{t("Nothing waiting")}</Stamp>
        <p>
          <b>{t("Nothing is waiting for pickup at {site}.", { site: title })}</b>
        </p>
        {visit.find?.magazin.length ? (
          <>
            <p className="muted">{t("Magazin titles from your wishlist can be ordered to the pickup shelf here for free.")}</p>
            <button className="btn soft" onClick={onFind}>
              <Icon name="package" size={16} /> {t("See Magazin titles in Find")}
            </button>
          </>
        ) : null}
        {p.waiting_reservations ? (
          <p className="muted small">{nt("{n} reservation still waiting", "{n} reservations still waiting", p.waiting_reservations)}</p>
        ) : null}
      </div>
    );
  return (
    <div className="vs-pickup">
      <p className="muted small vs-pickup-intro">
        <Icon name="info" size={14} /> {t('Reservations and orders waiting at the library ("Bereitstellungen"). Bring the card or the pickup code.')}
      </p>
      <p className="vs-pickup-sum">
        <Icon name="package" size={16} />{" "}
        <b>
          {nt("{n} to pick up", "{n} to pick up", nReady)}
          {p.ready.length ? " · " + nt("{n} card", "{n} cards", p.ready.length) : ""}
          {nConfirmed ? " · " + nt("{n} on the way", "{n} on the way", nConfirmed) : ""}
        </b>
      </p>
      {p.ready.map((r) => (
        <section className="vs-card vs-code" key={r.card}>
          {r.pickup_code ? (
            <div className="vs-codebox" aria-label={t("Pickup code")}>
              <span>{t("Code")}</span>
              <b>{r.pickup_code}</b>
            </div>
          ) : null}
          <div className="vs-code-t">
            <span className="vs-code-title">
              <span className="vs-who">{r.display_name}</span>
              <b>{nt("{n} item ready", "{n} items ready", r.ready_for_pickup)}</b>
            </span>
            <span className="muted small">
              {r.pickup_code ? t("Show this code at the machine or the desk.") : t("Bring the library card.")}{" "}
              {t("VÖBB counts what is ready but does not say which titles or at which library.")}{" "}
              <a href="https://www.voebb.de/" target="_blank" rel="noopener noreferrer">
                voebb.de
              </a>
            </span>
            {expired.has(r.card) ? <span className="warn small">{t("card expired - renew it at the desk")}</span> : null}
          </div>
        </section>
      ))}
      {orders.length ? (
        <section className="vs-card vs-flush">
          <div className="vs-head">
            <span className="sec-label">
              <Icon name="hourglass" size={13} /> {nConfirmed === orders.length ? t("Ordered · on the way") : t("Recent order attempts")}
            </span>
          </div>
          <ul className="vs-rows">
            {orders.map((o) => (
              <li className="vs-row" key={o.item_id + o.at}>
                <Cover cover={o.isbn || null} media={o.media} />
                <span className="row-text">
                  <Link to="/item/$id" params={{ id: o.item_id }} className="row-title stretch">
                    {o.title}
                  </Link>
                  <span className="row-sub">
                    {o.display_name} ·{" "}
                    {o.verified && o.magazin ? t("ordered {when} from the Magazin", { when: when(o.at) }) : when(o.at)}
                  </span>
                </span>
                <Stamp tone={o.verified ? "ink" : "warn"}>{o.verified ? t("Ordered") : t("not confirmed")}</Stamp>
              </li>
            ))}
          </ul>
          <p className="muted small vs-note-text">{t("Placed here in the last days. Once VÖBB has prepared an order it counts as ready above.")}</p>
        </section>
      ) : null}
      {p.waiting_reservations ? (
        <p className="muted small pad">{nt("{n} reservation still waiting", "{n} reservations still waiting", p.waiting_reservations)}</p>
      ) : null}
    </div>
  );
}
