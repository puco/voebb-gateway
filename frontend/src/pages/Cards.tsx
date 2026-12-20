/** Library cards: validity, counters, pickup code, the renew / order switches; refresh one
 * card or all (jobs), the renew check. Never a card number or password (hard rule 8). */
import { useMutation, useQuery } from "@tanstack/react-query";
import { cardsQuery, type CardStatus, type CardsStatus } from "../api/household";
import type { Job } from "../api/types";
import { useI18n } from "../i18n";
import { useJob, useStartJob } from "../jobs/JobsProvider";
import { isActive } from "../jobs/model";
import { Icon } from "../ui/Icon";
import { Empty, Notice, Stamp, TopBar } from "../ui/Page";
import { PullToRefresh } from "../ui/PullToRefresh";
import { Avatar, HIcon } from "./householdParts";
import "../styles/household.css";

export function CardsPage() {
  const { t, nt } = useI18n();
  const { data, error, isPending } = useQuery(cardsQuery);
  const refreshAll = useMutation<Job, Error, { origin: string }>({ mutationKey: ["refresh"] });
  const all = useJob("loans");
  const running = !!all && isActive(all);
  const refresh = () => refreshAll.mutate({ origin: "/app/cards" });
  const cards = data?.cards ?? [];
  return (
    <PullToRefresh onRefresh={refresh} label={t("Refresh all")}>
      <div className="hh-page cd-page">
        <TopBar
          title={t("Library cards")}
          count={cards.length > 1 ? cards.length : undefined}
          sub={
            data ? (
              <span className="hh-wide">
                {nt("{n} card in the household", "{n} cards in the household", cards.length)} · {t("loans, renewals and orders belong to a card")}
              </span>
            ) : null
          }
        >
          {cards.length > 1 ? (
            <button className="btn small primary" disabled={running} title={t("About 9 VÖBB requests per card")} onClick={refresh}>
              <Icon name="rotate-cw" size={15} className={running ? "spinning" : ""} /> {t("Refresh all")}
            </button>
          ) : null}
        </TopBar>
        {cards
          .filter((c) => c.stale)
          .map((c) => (
            <Notice key={c.name} tone="warn" icon="cloud-off">
              {t("Showing older data for {name} - VÖBB could not be asked just now.", { name: c.display_name })}
            </Notice>
          ))}
        {error && !data ? <Notice tone="bad">{error.message}</Notice> : null}
        {isPending && !data ? <div className="skeleton" style={{ height: 240, margin: 16 }} /> : null}
        {data && !cards.length ? <Empty icon="ticket" title={t("No library cards configured (VOEBB_ACCOUNTS).")} /> : null}
        <div className="cd-grid">
          {cards.map((c) => (
            <CardBox key={c.name} c={c} data={data!} />
          ))}
        </div>
        {cards.some((c) => c.card_expired) ? (
          <Notice icon="info">{t("An expired library card is renewed at a branch, at the service desk.")}</Notice>
        ) : null}
      </div>
    </PullToRefresh>
  );
}

const fmt = (iso: string) => iso.split("-").reverse().join(".");

function CardBox({ c, data }: { c: CardStatus; data: CardsStatus }) {
  const i18n = useI18n();
  const { t } = i18n;
  const start = useStartJob(`/cards/${encodeURIComponent(c.name)}/refresh`);
  const job = useJob(`loans:${c.name}`);
  const busy = start.isPending || (!!job && isActive(job));
  const s = c.summary;
  const valid = s?.card_valid_until;
  const n = (v: number | null | undefined) => (v === null || v === undefined ? "?" : v);
  const asOf = c.as_of ? i18n.time(Date.parse(c.as_of) / 1000) : "";
  return (
    <section className="hh-paper cd-card" id={"card-" + c.name}>
      <div className="cd-top">
        <Avatar name={c.display_name} tone={0} />
        <span className="cd-who">
          <b>{c.display_name}</b>
          {!c.error && valid ? (
            c.card_expired ? (
              <span className="bad small">{t("expired on {date}", { date: fmt(valid) })}</span>
            ) : (
              <span className={"small " + (c.card_expires_soon ? "warn" : "muted")}>{t("valid until {date}", { date: fmt(valid) })}</span>
            )
          ) : null}
        </span>
        {c.error ? (
          <Stamp tone="bad">{t("Error")}</Stamp>
        ) : c.card_expired ? (
          <Stamp tone="bad">{t("Card expired")}</Stamp>
        ) : s?.ready_for_pickup ? (
          <Stamp tone="ok">{t("Ready")}</Stamp>
        ) : null}
      </div>
      {c.error ? (
        <p className="bad small">{t("Could not load this card: {error}", { error: c.error })}</p>
      ) : (
        <>
          <div className="cd-tiles">
            <div>
              <b>{c.loans}</b>
              <span>{t("Loans")}</span>
            </div>
            <div>
              <b>{n(s?.reservations)}</b>
              <span>{t("Reserved")}</span>
            </div>
            <div className={s?.ready_for_pickup ? "ok" : ""}>
              <b>{n(s?.ready_for_pickup)}</b>
              <span>{t("Ready")}</span>
            </div>
            <div>
              <b>{n(s?.orders)}</b>
              <span>{t("Ordered")}</span>
            </div>
          </div>
          <ul className="cd-switches">
            <li className={c.card_expired ? "blocked" : c.allow_renew ? "on" : "off"}>
              <Icon name="rotate-cw" size={14} /> <b>{t("Renew")}:</b>{" "}
              {c.card_expired ? t("blocked · card expired") : c.allow_renew ? t("on") : `${t("off")} · VOEBB_ALLOW_RENEW`}
            </li>
            <li className={c.allow_order ? "on" : "off"}>
              <Icon name="package" size={14} /> <b>{t("Order")}:</b>{" "}
              {c.allow_order
                ? `${t("on")} · ${t("{n} of {max} today (household)", { n: data.orders_today, max: data.max_orders })}`
                : `${t("off")} · VOEBB_ALLOW_ORDER`}
            </li>
            {s?.pickup_code ? (
              <li>
                <Icon name="package-check" size={14} /> <b>{t("Pickup code")}:</b> <span className="cd-code">{s.pickup_code}</span>
              </li>
            ) : null}
          </ul>
          {c.card_expires_soon && !c.card_expired && valid ? (
            <Notice tone="warn">{t("Library card expires on {date}.", { date: fmt(valid) })}</Notice>
          ) : null}
          {c.warning ? <Notice tone="warn">{c.warning}</Notice> : null}
        </>
      )}
      <div className="cd-foot">
        <span className={"muted small" + (c.stale ? " warn" : "")}>
          {c.error ? "" : c.refreshing || busy ? t("refreshing ...") : c.stale ? `${t("Older data")} · ${asOf}` : t("As of {when}", { when: asOf })}
        </span>
        <button
          className="icon-btn ring"
          title={t("Fetch live from VÖBB")}
          aria-label={t("Fetch live from VÖBB")}
          disabled={busy}
          onClick={() => start.mutate({ origin: "/app/cards" })}
        >
          <Icon name="rotate-cw" size={15} className={busy ? "spinning" : ""} />
        </button>
        {c.loans ? (
          <a className="btn small" href={`/app/renew?card=${encodeURIComponent(c.name)}`}>
            <HIcon name="list" size={14} /> {t("Renew check")}
          </a>
        ) : null}
      </div>
    </section>
  );
}
