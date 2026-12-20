/** Loans of every card, like the web app's dashboard (GET /web/ -> dashboard.html): reader
 * chips, overdue / this week / in the bag, sort, branch and media filters, List/Cards, the
 * refresh with its progress and result, "Check renewals", read marks and "who read it?" for
 * returned loans. Phones keep the swipe rows and cover grid; desktops get the table. */
import { useMutation, useQuery } from "@tanstack/react-query";
import { useNavigate, useSearch } from "@tanstack/react-router";
import { NAV_FIND } from "../app/nav";
import { NavAnchor } from "../ui/NavAnchor";
import { useCallback, useMemo, useState } from "react";
import { loanExtrasQuery, type LoanExtra } from "../api/loans";
import { useReturnedAnswer, useSkipAllReturned, type Pending } from "../api/reading";
import { loansQuery } from "../api/queries";
import type { Job, Loan } from "../api/types";
import { useDesktop } from "../hooks/desktop";
import { useFlash } from "../hooks/flash";
import { useRenewQueue } from "../hooks/renew";
import { useCards, useSession } from "../hooks/session";
import { useI18n } from "../i18n";
import { useJob } from "../jobs/JobsProvider";
import { Cover } from "../ui/Cover";
import { Icon } from "../ui/Icon";
import { Empty, Freshness, Notice, Section, Stamp, TopBar } from "../ui/Page";
import { PullToRefresh } from "../ui/PullToRefresh";
import { LoanCard, LoanRow, LoanSheet } from "./loanParts";
import { LoanDeskCard, LoanState, LoanTableRow, ReadTick } from "./loansDesk";
import {
  branchesOf,
  countLoans,
  ddmm,
  filterLoans,
  groupLoans,
  mediaTypesOf,
  parseFilters,
  type DueFilter,
  type LoanFilters,
  type LoanSort,
} from "./loansFilter";
import { useStartRenewCheck } from "./Renew";
import "../styles/loans.css";

const VIEW_KEY = "voebb-loans-view";
const SORT_KEY = "voebb-loans-sort";
const RESULT_CLOSED = "voebb-loans-result-closed";

export type LoansSearch = { card?: string; due?: string; branch?: string; media?: string };

export function validateLoansSearch(s: Record<string, unknown>): LoansSearch {
  const str = (v: unknown) => (typeof v === "string" && v ? v : undefined);
  return { card: str(s.card), due: str(s.due), branch: str(s.branch), media: str(s.media) };
}

export function useRefreshLoans() {
  const refresh = useMutation<Job, Error, { origin: string }>({ mutationKey: ["refresh"] });
  return useCallback(() => refresh.mutate({ origin: "/app/loans" }), [refresh]);
}

export function LoansPage() {
  const i18n = useI18n();
  const { t, nt } = i18n;
  const desktop = useDesktop();
  const { data, isPending, error } = useQuery(loansQuery);
  const extras = useQuery(loanExtrasQuery).data;
  const session = useSession();
  const cards = useCards();
  const renew = useRenewQueue();
  const refresh = useRefreshLoans();
  const check = useStartRenewCheck();
  const running = useJob("loans");
  const refreshing = running?.state === "running" || running?.state === "queued";
  const search = useSearch({ from: "/loans" });
  const navigate = useNavigate();
  const [sort, setSortState] = useState<string | null>(() => localStorage.getItem(SORT_KEY));
  const filters = parseFilters(search, sort);
  const [view, setView] = useState<"cards" | "list">(() => {
    const v = localStorage.getItem(VIEW_KEY);
    return v === "list" || v === "cards" ? v : window.innerWidth >= 1024 ? "list" : "cards";
  });
  const [open, setOpen] = useState<Loan | null>(null);
  const flash = useFlash(data?.loans, (l) => l.key + l.card, (l) => `${l.due_date}|${l.renewals}`);

  const all = useMemo(() => data?.loans ?? [], [data]);
  const shown = useMemo(() => filterLoans(all, filters), [all, filters]);
  const groups = groupLoans(shown, filters.sort);
  const counts = countLoans(all);
  const extraOf = useMemo(() => {
    const m = new Map<string, LoanExtra>();
    for (const x of extras?.loans ?? []) m.set(x.card + "\u0000" + x.key, x);
    return (l: Loan) => m.get(l.card + "\u0000" + l.key);
  }, [extras]);
  const branches = branchesOf(all);
  const mediaTypes = mediaTypesOf(all);
  const withLoans = (data?.cards ?? []).filter((c) => all.some((l) => l.card === c.name));
  const many = withLoans.length > 1;
  const showWho = many && !filters.card;
  const nameOf = (card: string) => cards[card]?.display_name ?? card;
  const oldest = data?.cards.map((c) => c.as_of).filter(Boolean).sort()[0];
  const bgRefreshing = data?.cards.some((c) => c.refreshing);

  const setFilter = (over: Partial<LoanFilters>) => {
    const next = { ...filters, ...over };
    void navigate({
      to: "/loans",
      search: {
        card: next.card || undefined,
        due: next.due || undefined,
        branch: next.branch || undefined,
        media: next.media || undefined,
      },
      replace: true,
    });
  };
  const setSort = (s: LoanSort) => {
    localStorage.setItem(SORT_KEY, s);
    setSortState(s);
  };
  const pickView = (v: "cards" | "list") => {
    localStorage.setItem(VIEW_KEY, v);
    setView(v);
  };
  const checkCard = (withLoans.find((c) => c.name === filters.card) ?? withLoans[0])?.name;

  const sub = [
    all.length ? nt("{n} loan", "{n} loans", all.length) : "",
    many ? nt("on {n} card", "on {n} cards", withLoans.length) : "",
    data?.next_due ? t("next due {date}", { date: `${i18n.date(data.next_due, { weekday: "short" })} ${ddmm(data.next_due)}` }) : "",
  ]
    .filter(Boolean)
    .join(" · ");

  const refreshLabel = refreshing
    ? `${running?.done ?? 0}/${running?.total || withLoans.length || 1}`
    : oldest
      ? t("Refreshed {time}", { time: i18n.time(Date.parse(oldest) / 1000) })
      : t("Refresh");

  const dueChips: [DueFilter, string, string, string, number][] = [
    ["overdue", nt("{n} overdue", "{n} overdue", counts.overdue), "triangle-alert", "bad", counts.overdue],
    ["week", nt("{n} this week", "{n} this week", counts.week), "calendar-clock", "warn", counts.week],
    ["bag", nt("{n} in the bag", "{n} in the bag", counts.bag), "shopping-bag", "brand", counts.bag],
  ];

  return (
    <PullToRefresh onRefresh={refresh} label={t("Refresh loans")}>
      <TopBar
        title={t("Loans")}
        count={data ? all.length : undefined}
        sub={desktop ? sub || undefined : <Freshness asOf={oldest} refreshing={refreshing || bgRefreshing} />}
      >
        {desktop ? (
          <>
            <button className="btn refresh-btn" onClick={refresh} disabled={refreshing} title={t("About 9 VÖBB requests per card")}>
              <Icon name="refresh-cw" size={16} className={refreshing ? "spinning" : ""} /> {refreshLabel}
            </button>
            {checkCard ? (
              <button
                className="btn primary"
                onClick={() => check.mutate(checkCard)}
                disabled={check.isPending}
                title={`${t("Check renewals…")} · ${nameOf(checkCard)}`}
              >
                <Icon name="refresh-cw" size={16} /> {t("Check renewals")}
              </button>
            ) : null}
          </>
        ) : (
          <>
            <button className="icon-btn" onClick={() => pickView(view === "cards" ? "list" : "cards")} aria-label={view === "cards" ? t("List") : t("Cards")}>
              <Icon name={view === "cards" ? "list" : "layout-grid"} size={19} />
            </button>
            {checkCard ? (
              <button className="icon-btn" onClick={() => check.mutate(checkCard)} disabled={check.isPending} aria-label={t("Check renewals")}>
                <Icon name="calendar-clock" size={19} />
              </button>
            ) : null}
            <button className="icon-btn" onClick={refresh} aria-label={t("Refresh loans")} disabled={refreshing}>
              <Icon name="rotate-cw" size={19} className={refreshing ? "spinning" : ""} />
            </button>
          </>
        )}
      </TopBar>

      {refreshing ? <RefreshLive job={running} names={(session?.cards ?? []).map((c) => c.display_name)} /> : null}
      {running && running.state === "done" && running.kind === "refresh_loans" ? <RefreshResult job={running} many={many} onRetry={refresh} /> : null}
      {check.error ? <Notice tone="bad">{check.error.message}</Notice> : null}

      {data?.cards
        .filter((c) => c.error || c.warning || c.card_expired)
        .map((c) => (
          <Notice key={c.name} tone={c.error || c.card_expired ? "bad" : "warn"} icon="triangle-alert">
            <b>{c.display_name}:</b> {c.error ? t("could not be loaded") : c.card_expired ? t("library card expired") : c.warning}
            {c.error || c.card_expired ? (
              <>
                {" – "}
                <a href="/web/cards">{t("Cards")}</a>
              </>
            ) : null}
          </Notice>
        ))}
      {extras?.returned.length ? <ReturnedPanel rows={extras.returned} /> : null}
      {error && !data ? <Notice tone="bad">{error.message}</Notice> : null}
      {isPending && !data ? <LoansSkeleton /> : null}
      {data && all.length === 0 ? <Empty icon="book-open" title={t("Nothing on loan.")} /> : null}

      {all.length ? (
        <div className="loan-tools">
          <div className="chips" role="toolbar" aria-label={t("Filter")}>
            {many ? (
              <>
                <button type="button" className={"chip" + (!filters.card ? " active" : "")} aria-pressed={!filters.card} onClick={() => setFilter({ card: "" })}>
                  {t("Everyone")}
                </button>
                {withLoans.map((c) => (
                  <button
                    key={c.name}
                    type="button"
                    className={"chip" + (filters.card === c.name ? " active" : "")}
                    aria-pressed={filters.card === c.name}
                    onClick={() => setFilter({ card: filters.card === c.name ? "" : c.name })}
                  >
                    {c.display_name}
                  </button>
                ))}
                <span className="chip-sep" aria-hidden="true" />
              </>
            ) : null}
            {dueChips
              .filter(([key, , , , n]) => n || filters.due === key)
              .map(([key, label, icon, tone]) => (
                <button
                  key={key}
                  type="button"
                  className={`chip tone-${tone}` + (filters.due === key ? " on" : "")}
                  aria-pressed={filters.due === key}
                  onClick={() => setFilter({ due: filters.due === key ? "" : key })}
                >
                  <Icon name={icon} size={14} /> {label}
                </button>
              ))}
          </div>
          <div className="tool-fields">
            <label className="sort">
              <Icon name="arrow-down-wide-narrow" size={15} />
              <span className="sr-only">{t("Sort")}</span>
              <select value={filters.sort} onChange={(e) => setSort(e.target.value as LoanSort)} aria-label={t("Sort")}>
                <option value="due">{t("Due date")}</option>
                <option value="title">{t("Title")}</option>
                <option value="author">{t("Author")}</option>
              </select>
            </label>
            {branches.length > 1 || filters.branch ? (
              <select value={filters.branch} onChange={(e) => setFilter({ branch: e.target.value })} aria-label={t("Branch")}>
                <option value="">{t("All branches")}</option>
                {branches.map((b) => {
                  const x = extras?.loans.find((e) => all.some((l) => l.library === b && l.key === e.key));
                  return (
                    <option key={b} value={b} title={b}>
                      {x?.branch_preferred ? "★ " : ""}
                      {x?.branch_short || b}
                    </option>
                  );
                })}
              </select>
            ) : null}
            {mediaTypes.length > 1 || filters.media ? (
              <select value={filters.media} onChange={(e) => setFilter({ media: e.target.value })} aria-label={t("Media type")}>
                <option value="">{t("All media types")}</option>
                {mediaTypes.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
            ) : null}
            <div className="seg" role="group" aria-label={t("View")}>
              {(["list", "cards"] as const).map((v) => (
                <button key={v} type="button" className={view === v ? "on" : undefined} aria-pressed={view === v} onClick={() => pickView(v)}>
                  <Icon name={v === "list" ? "list" : "layout-grid"} size={15} />
                  <span>{v === "list" ? t("List") : t("Cards")}</span>
                </button>
              ))}
            </div>
          </div>
        </div>
      ) : null}

      {all.length && !groups.length ? (
        <div className="paper empty-filters">
          <p>
            {t("No loans match these filters.")}{" "}
            <button type="button" className="linkish" onClick={() => setFilter({ card: "", due: "", branch: "", media: "" })}>
              {t("Clear filters")}
            </button>
          </p>
        </div>
      ) : null}

      {desktop && view === "list" && groups.length ? (
        <section className="paper loan-list">
          {groups.map((g) => (
            <div key={g.key || "all"}>
              {g.key ? (
                <div className={"group-head " + g.key}>
                  <span className="sec-label">
                    {groupLabel(g.key, t)} · {g.loans.length}
                  </span>
                </div>
              ) : null}
              <ul className="lrows loan-rows">
                {g.loans.map((l) => (
                  <LoanTableRow
                    key={l.card + l.key}
                    loan={l}
                    extra={extraOf(l)}
                    who={showWho ? nameOf(l.card) : undefined}
                    renewing={renew.renewing(l)}
                    flash={flash.has(l.key + l.card)}
                    onOpen={setOpen}
                  />
                ))}
              </ul>
            </div>
          ))}
        </section>
      ) : null}

      {desktop && view === "cards"
        ? groups.map((g) => (
            <section key={g.key || "all"}>
              {g.key ? (
                <h2 className={"sec-label group-label " + g.key}>
                  {groupLabel(g.key, t)} · {g.loans.length}
                </h2>
              ) : null}
              <div className="loan-cards">
                {g.loans.map((l) => (
                  <LoanDeskCard
                    key={l.card + l.key}
                    loan={l}
                    extra={extraOf(l)}
                    who={showWho ? nameOf(l.card) : undefined}
                    renewing={renew.renewing(l)}
                    flash={flash.has(l.key + l.card)}
                    onOpen={setOpen}
                  />
                ))}
              </div>
            </section>
          ))
        : null}

      {!desktop
        ? groups.map((g) => (
            <section key={g.key || "all"}>
              {g.key ? <Section title={`${groupLabel(g.key, t)} · ${g.loans.length}`} tone={g.key === "overdue" ? "bad" : undefined} /> : null}
              {view === "cards" ? (
                <div className="loan-grid">
                  {g.loans.map((l) => (
                    <LoanCard key={l.card + l.key} loan={l} cards={cards} renewing={renew.renewing(l)} flash={flash.has(l.key + l.card)} onOpen={setOpen} />
                  ))}
                </div>
              ) : (
                <div className="sheet-list">
                  {g.loans.map((l) => (
                    <LoanRow
                      key={l.card + l.key}
                      loan={l}
                      cards={cards}
                      renewAdd={renew.add}
                      renewing={renew.renewing(l)}
                      flash={flash.has(l.key + l.card)}
                      onOpen={setOpen}
                      showCard={showWho}
                      extra={<PhoneState loan={l} extra={extraOf(l)} />}
                    />
                  ))}
                </div>
              )}
            </section>
          ))
        : null}

      <LoanSheet loan={open} cards={cards} onClose={() => setOpen(null)} renewAdd={renew.add}>
        {open ? <SheetRead loan={open} extra={extraOf(open)} /> : null}
      </LoanSheet>
    </PullToRefresh>
  );
}

function groupLabel(key: string, t: (m: string) => string): string {
  return key === "overdue" ? t("Overdue") : key === "week" ? t("This week") : t("Later");
}

/** Phone rows show bag / home / can't renew themselves (LoanStamps); this adds the rest of
 * the web app's states: read before, renewed n×. */
function PhoneState({ loan, extra }: { loan: Loan; extra?: LoanExtra }) {
  if (loan.in_bag || loan.stays_home || loan.renewal_blocked) return null;
  if (!extra?.read_before && !loan.renewals) return null;
  return <LoanState loan={loan} extra={extra} />;
}

function SheetRead({ loan, extra }: { loan: Loan; extra?: LoanExtra }) {
  if (!extra?.readable) return null;
  return (
    <div className="sheet-actions">
      <ReadTick loan={loan} extra={extra} full />
    </div>
  );
}

/** While the refresh runs: each card ✓ when read, … for the one being read, and a meter. */
function RefreshLive({ job, names }: { job: Job | undefined; names: string[] }) {
  const { t } = useI18n();
  const done = job?.done ?? 0;
  const total = job?.total || names.length || 1;
  return (
    <div className="refresh-live" role="status">
      <div className="refresh-line">
        <span className="names">
          {names.map((n, i) => n + (i < done ? " ✓" : i === done ? " …" : "")).join(" · ")}
        </span>
        <span className="muted small">{t("runs in the background")}</span>
      </div>
      <div className="bar">
        <span style={{ width: `${Math.round((100 * done) / total)}%` }} />
      </div>
    </div>
  );
}

type RefreshRow = { title: string; who: string; card: string };

/** What the last refresh found: returned and registered, new loans, cards that failed.
 * Closed stays closed for that result. */
function RefreshResult({ job, many, onRetry }: { job: Job; many: boolean; onRetry: () => void }) {
  const { t } = useI18n();
  const finished = String(job.finished_at ?? job.id);
  const [closed, setClosed] = useState(() => localStorage.getItem(RESULT_CLOSED) === finished);
  const r = job.result as { returned?: RefreshRow[]; new?: RefreshRow[]; errors?: string[] };
  if (closed) return null;
  const returned = r.returned ?? [];
  const fresh = r.new ?? [];
  const errors = r.errors ?? [];
  const close = () => {
    localStorage.setItem(RESULT_CLOSED, finished);
    setClosed(true);
  };
  const list = (rows: RefreshRow[], stamp: string, tone: string) => (
    <ul className="rr-list">
      {rows.map((x, i) => (
        <li key={i}>
          <span className="t">
            <b>{x.title}</b>
            {many ? <span className="muted small"> {x.who}</span> : null}
          </span>
          <Stamp tone={tone}>{stamp}</Stamp>
        </li>
      ))}
    </ul>
  );
  return (
    <section className="paper refresh-result">
      <div className="rr-head">
        <Icon name="circle-check" size={16} className="ok" />
        <b>{t("Loans refreshed")}</b>
        <button type="button" className="icon-btn rr-close" onClick={close} aria-label={t("Close")}>
          <Icon name="x" size={15} />
        </button>
      </div>
      <div className="rr-cols">
        {returned.length ? (
          <div className="rr-col">
            <span className="sec-label">
              <Icon name="undo-2" size={13} /> {t("Returned and registered · {n}", { n: returned.length })}
            </span>
            {list(returned, t("Returned"), "ok")}
          </div>
        ) : null}
        {fresh.length ? (
          <div className="rr-col">
            <span className="sec-label">
              <Icon name="plus" size={13} /> {t("New loans · {n}", { n: fresh.length })}
            </span>
            {list(fresh, t("New"), "brand")}
          </div>
        ) : null}
        {errors.length ? (
          <div className="rr-col">
            <span className="sec-label bad">
              <Icon name="triangle-alert" size={13} /> {t("Could not refresh · {n}", { n: errors.length })}
            </span>
            {errors.map((e) => (
              <p key={e} className="bad small">
                {e}
              </p>
            ))}
            <button className="btn small" onClick={onRetry}>
              <Icon name="refresh-cw" size={14} /> {t("Try again")}
            </button>
          </div>
        ) : null}
        {!returned.length && !fresh.length && !errors.length ? <p className="muted small">{t("Nothing was returned since the last check.")}</p> : null}
      </div>
    </section>
  );
}

const RETURNED_SHOWN = 3;

/** Returned loans: who read them? The card's readers first, someone else, or nobody (the
 * web app asks this on its Reading page; Loans links there). Phones get a one-line bar
 * with the count and the covers that opens on tap, so the loans stay on the first screen;
 * desktops show the rows at once. */
function ReturnedPanel({ rows }: { rows: Pending[] }) {
  const { t, nt } = useI18n();
  const session = useSession();
  const desktop = useDesktop();
  const [open, setOpen] = useState(false);
  const shown = desktop || open;
  const answer = useReturnedAnswer();
  const skipAll = useSkipAllReturned();
  const readers = session?.readers ?? [];
  const name = (id: string) => readers.find((r) => r.id === id)?.name ?? id;
  const cardName = (card: string) => session?.cards.find((c) => c.name === card)?.display_name ?? card;
  const { date } = useI18n();
  const label = (
    <>
      <Icon name="undo-2" size={16} />
      <span className="sec-label">{t("Returned - who read it?")}</span>
      <span className="returned-count">{rows.length}</span>
    </>
  );
  return (
    <section className={"paper returned" + (shown ? "" : " folded")}>
      <div className="paper-head">
        {desktop ? (
          label
        ) : (
          <button type="button" className="returned-toggle" aria-expanded={open} aria-controls="returned-rows" onClick={() => setOpen((o) => !o)}>
            {label}
            {open ? null : (
              <span className="returned-covers" aria-hidden="true">
                {rows.slice(0, 3).map((row) => (
                  <Cover key={row.card + row.key} cover={row.isbn || null} media={row.media_type} className="cover" />
                ))}
              </span>
            )}
            <Icon name="chevron-down" size={18} className="returned-chev" />
          </button>
        )}
        {shown ? (
          <button type="button" className="btn small ghost" onClick={() => skipAll.mutate()} disabled={skipAll.isPending}>
            {t("Dismiss all")}
          </button>
        ) : null}
      </div>
      {shown ? (
        <ul className="lrows" id="returned-rows">
          {rows.slice(0, RETURNED_SHOWN).map((row) => {
            const others = readers.filter((r) => !row.readers.includes(r.id));
            const pick = (reader: string) => answer.mutate({ card: row.card, key: row.key, reader });
            return (
              <li key={row.card + row.key} className="rd-row">
                <Cover cover={row.isbn || null} media={row.media_type} className="cover" />
                <div className="t">
                  <span className="title">{row.title}</span>
                  <span className="sub">
                    {row.author ? <span>{row.author}</span> : null}
                    <span>
                      {t("{card}'s card", { card: cardName(row.card) })}
                      {row.returned_at
                        ? " · " + t("returned {date}", { date: date(new Date(row.returned_at * 1000).toISOString()) })
                        : ""}
                    </span>
                  </span>
                </div>
                <div className="rd-who">
                  {row.readers.map((r) => (
                    <button key={r} type="button" className="btn small primary" onClick={() => pick(r)}>
                      <Icon name="check" size={14} /> {name(r)}
                    </button>
                  ))}
                  {others.length ? (
                    <select aria-label={t("someone else…")} value="" onChange={(e) => e.target.value && pick(e.target.value)}>
                      <option value="">{t("someone else…")}</option>
                      {others.map((r) => (
                        <option key={r.id} value={r.id}>
                          {r.name}
                        </option>
                      ))}
                    </select>
                  ) : null}
                  <button type="button" className="icon-btn ring" title={t("Nobody read it")} aria-label={t("Nobody read it")} onClick={() => pick("")}>
                    <Icon name="x" size={15} />
                  </button>
                </div>
              </li>
            );
          })}
        </ul>
      ) : null}
      {shown && rows.length > RETURNED_SHOWN ? (
        <ReadingLink>{nt("{n} returned book: who read it?", "{n} returned books: who read them?", rows.length - RETURNED_SHOWN)} →</ReadingLink>
      ) : null}
    </section>
  );
}

const READING = NAV_FIND.find((n) => n.to === "/reading")!;

function ReadingLink({ children }: { children: React.ReactNode }) {
  return (
    <p className="paper-foot">
      <NavAnchor item={READING}>{children}</NavAnchor>
    </p>
  );
}

function LoansSkeleton() {
  return (
    <div className="loan-grid" aria-hidden="true">
      {Array.from({ length: 6 }, (_, i) => (
        <div key={i} className="loan-card">
          <span className="loan-cover skeleton" />
          <span className="skeleton" style={{ height: 14, margin: "8px 6px" }} />
        </div>
      ))}
    </div>
  );
}
