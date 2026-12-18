import { useMutation, useQuery } from "@tanstack/react-query";
import { useCallback, useMemo, useState } from "react";
import { loansQuery } from "../api/queries";
import type { Job, Loan } from "../api/types";
import { useFlash } from "../hooks/flash";
import { useRenewQueue } from "../hooks/renew";
import { useCards } from "../hooks/session";
import { useI18n } from "../i18n";
import { useJob } from "../jobs/JobsProvider";
import { Icon } from "../ui/Icon";
import { Chip, Empty, Freshness, Notice, Section, TopBar } from "../ui/Page";
import { PullToRefresh } from "../ui/PullToRefresh";
import { LoanCard, LoanRow, LoanSheet } from "./loanParts";

type Filter = { kind: "all" } | { kind: "overdue" } | { kind: "bag" } | { kind: "card"; card: string };
const VIEW_KEY = "voebb-loans-view";

export function useRefreshLoans() {
  const refresh = useMutation<Job, Error, { origin: string }>({ mutationKey: ["refresh"] });
  return useCallback(() => refresh.mutate({ origin: "/app/loans" }), [refresh]);
}

export function LoansPage() {
  const i18n = useI18n();
  const { t, nt } = i18n;
  const { data, isPending, error } = useQuery(loansQuery);
  const cards = useCards();
  const renew = useRenewQueue();
  const refresh = useRefreshLoans();
  const running = useJob("loans");
  const refreshing = running?.state === "running" || running?.state === "queued";
  const [filter, setFilter] = useState<Filter>({ kind: "all" });
  const [view, setView] = useState<"cards" | "list">(() => (localStorage.getItem(VIEW_KEY) === "list" ? "list" : "cards"));
  const [open, setOpen] = useState<Loan | null>(null);
  const flash = useFlash(data?.loans, (l) => l.key + l.card, (l) => `${l.due_date}|${l.renewals}`);

  const loans = useMemo(() => {
    const all = data?.loans ?? [];
    switch (filter.kind) {
      case "overdue":
        return all.filter((l) => l.due_group === "overdue");
      case "bag":
        return all.filter((l) => l.in_bag);
      case "card":
        return all.filter((l) => l.card === filter.card);
      default:
        return all;
    }
  }, [data, filter]);

  const groups: [string, Loan[], "bad" | undefined][] = [
    [t("Overdue"), loans.filter((l) => l.due_group === "overdue"), "bad"],
    [t("This week"), loans.filter((l) => l.due_group === "week"), undefined],
    [t("Later"), loans.filter((l) => l.due_group === "later"), undefined],
  ];
  const oldest = data?.cards.map((c) => c.as_of).filter(Boolean).sort()[0];
  const bgRefreshing = data?.cards.some((c) => c.refreshing);
  const toggleView = () => {
    const next = view === "cards" ? "list" : "cards";
    localStorage.setItem(VIEW_KEY, next);
    setView(next);
  };
  const cardNames = data?.cards ?? [];

  return (
    <PullToRefresh onRefresh={refresh} label={t("Refresh loans")}>
      <TopBar
        title={t("Loans")}
        count={data ? data.loans.length : undefined}
        sub={<Freshness asOf={oldest} refreshing={refreshing || bgRefreshing} />}
      >
        <button className="icon-btn" onClick={toggleView} aria-label={view === "cards" ? t("List") : t("Cards")}>
          <Icon name={view === "cards" ? "list" : "layout-grid"} size={19} />
        </button>
        <button className="icon-btn" onClick={refresh} aria-label={t("Refresh loans")} disabled={refreshing}>
          <Icon name="rotate-cw" size={19} className={refreshing ? "spinning" : ""} />
        </button>
      </TopBar>
      <div className="chips" role="toolbar">
        <Chip active={filter.kind === "all"} onClick={() => setFilter({ kind: "all" })}>
          {t("All")}
        </Chip>
        {data?.counts.overdue ? (
          <Chip dot="bad" active={filter.kind === "overdue"} onClick={() => setFilter({ kind: "overdue" })}>
            {nt("{n} overdue", "{n} overdue", data.counts.overdue)}
          </Chip>
        ) : null}
        {data?.counts.bag ? (
          <Chip dot="brand" active={filter.kind === "bag"} onClick={() => setFilter({ kind: "bag" })}>
            {nt("{n} in the bag", "{n} in the bag", data.counts.bag)}
          </Chip>
        ) : null}
        {cardNames.length > 1
          ? cardNames.map((c) => (
              <Chip
                key={c.name}
                active={filter.kind === "card" && filter.card === c.name}
                onClick={() => setFilter({ kind: "card", card: c.name })}
              >
                {c.display_name}
              </Chip>
            ))
          : null}
      </div>
      {data?.cards
        .filter((c) => c.error || c.warning || c.card_expired)
        .map((c) => (
          <Notice key={c.name} tone={c.error || c.card_expired ? "bad" : "warn"} icon="triangle-alert">
            <b>{c.display_name}:</b> {c.error ?? (c.card_expired ? t("The card has expired.") : c.warning)}
          </Notice>
        ))}
      {error && !data ? <Notice tone="bad">{error.message}</Notice> : null}
      {isPending && !data ? <LoansSkeleton /> : null}
      {data && loans.length === 0 ? <Empty icon="book-open" title={t("Nothing on loan.")} /> : null}
      {groups.map(([label, rows, tone]) =>
        rows.length ? (
          <section key={label}>
            <Section title={`${label} · ${rows.length}`} tone={tone} />
            {view === "cards" ? (
              <div className="loan-grid">
                {rows.map((l) => (
                  <LoanCard
                    key={l.card + l.key}
                    loan={l}
                    cards={cards}
                    renewing={renew.renewing(l)}
                    flash={flash.has(l.key + l.card)}
                    onOpen={setOpen}
                  />
                ))}
              </div>
            ) : (
              <div className="sheet-list">
                {rows.map((l) => (
                  <LoanRow
                    key={l.card + l.key}
                    loan={l}
                    cards={cards}
                    renewAdd={renew.add}
                    renewing={renew.renewing(l)}
                    flash={flash.has(l.key + l.card)}
                    onOpen={setOpen}
                  />
                ))}
              </div>
            )}
          </section>
        ) : null,
      )}
      <LoanSheet loan={open} cards={cards} onClose={() => setOpen(null)} renewAdd={renew.add} />
    </PullToRefresh>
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
