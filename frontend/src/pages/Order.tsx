import { useQuery } from "@tanstack/react-query";
import { useNavigate, useRouter, useSearch } from "@tanstack/react-router";
import { useState } from "react";
import { orderPlanQuery } from "../api/visit";
import { useI18n } from "../i18n";
import { useJobs, useStartJob } from "../jobs/JobsProvider";
import { isActive } from "../jobs/model";
import { Cover } from "../ui/Cover";
import { Icon } from "../ui/Icon";
import { Notice, Stamp, TopBar } from "../ui/Page";
import "../styles/visit.css";

export type OrderSearch = { item_id?: string; account?: string; branch?: string; next?: string };

/** An in-app path to go back to ("/app/item/AK1"), never another site ("//evil", "https:"). */
export function isAppPath(v: unknown): v is string {
  return typeof v === "string" && /^\/app\/[^/\\]/.test(v) && !v.includes("//");
}

export function validateOrderSearch(s: Record<string, unknown>): OrderSearch {
  const str = (v: unknown) => (typeof v === "string" && v ? v : undefined);
  return {
    item_id: str(s.item_id),
    account: str(s.account),
    branch: str(s.branch),
    next: s.next === "find" || s.next === "wishlist" || isAppPath(s.next) ? s.next : undefined,
  };
}

type OrderVars = { item_id: string; account: string; branch: string; dry_run: false };

/** Order a Magazin copy to the pickup shelf (free). The page is the dry run - built from
 * cached data, nothing sent to VÖBB - and only "Order" places it: one job, the final step
 * sent once and never repeated (hard rule 9; the server checks every guard again). */
export function OrderPage() {
  const i18n = useI18n();
  const { t } = i18n;
  const search = useSearch({ strict: false }) as OrderSearch;
  const router = useRouter();
  const navigate = useNavigate();
  const [card, setCard] = useState("");
  const itemId = search.item_id ?? "";
  const { data: plan, error, isPending, isFetching } = useQuery(orderPlanQuery(itemId, card || search.account || "", search.branch ?? ""));
  const place = useStartJob<OrderVars>("/order");
  const { jobs } = useJobs();
  const job = place.data ? (jobs.find((j) => j.id === place.data!.id) ?? place.data) : undefined;
  const running = place.isPending || (!!job && isActive(job));
  const back = () => {
    if (window.history.length > 1) router.history.back();
    else if (isAppPath(search.next)) router.history.push(search.next);
    else void navigate(search.next === "find" && search.branch ? { to: "/visit", search: { branch: search.branch, tab: "find" } } : { to: "/wishlist" });
  };
  const fee = (n: number) =>
    new Intl.NumberFormat(i18n.lang === "en" ? "en-IE" : i18n.lang, { style: "currency", currency: "EUR" }).format(n);
  const chosen = plan?.cards.find((c) => c.name === plan.account);
  const orderedMine = plan?.ordered_today.filter((o) => o.account === plan.account) ?? [];
  const blocked = !plan || !!error || !plan.allowed || plan.limit_reached || isFetching || orderedMine.length > 0;
  const clock = (at: number) =>
    new Date(at * 1000).toLocaleTimeString(i18n.lang === "en" ? "en-GB" : i18n.lang, { hour: "2-digit", minute: "2-digit" });
  const result = job?.result as { verified?: boolean; text?: string } | undefined;
  return (
    <div className="vo-page">
      <TopBar title={t("Order from the Magazin")} back icon="package" />
      {!itemId ? <Notice tone="bad">{t("Nothing found.")}</Notice> : null}
      {isPending && itemId ? <div className="skeleton" style={{ height: 320, margin: 16 }} /> : null}
      {error && !plan ? (
        <Notice tone="bad" icon="ban">
          {error.message}
        </Notice>
      ) : null}
      {plan ? (
        <section className="vs-card vo-sheet">
          <div className="vo-item">
            <Cover cover={plan.isbn || null} media={plan.media} className="cover big" />
            <div className="row-text">
              <b className="vo-title">{plan.title}</b>
              <span className="muted small">
                {plan.author}
                {plan.wishers.length
                  ? (plan.author ? " · " : "") + t("on the wishlist of {names}", { names: plan.wishers.join(", ") })
                  : null}
              </span>
              <span className="vo-copy">
                {plan.copy.shelf_mark ? <span className="sig big">{plan.copy.shelf_mark}</span> : null}
                <span className="muted small">
                  {plan.copy.short}
                  {plan.copy.location ? " · " + plan.copy.location : ""}
                </span>
                {plan.expected_fee === 0 ? <Stamp tone="brand">{t("Free")}</Stamp> : null}
              </span>
            </div>
          </div>
          <dl className="vo-facts">
            <dt>
              <Icon name="map-pin" size={14} /> {t("Waits on the pickup shelf at")}
            </dt>
            <dd>{plan.pickup_short}</dd>
            <dt>
              <Icon name="info" size={14} /> {t("Expected fee")}
            </dt>
            <dd>
              {fee(plan.expected_fee)} · {t("own library, no express order")}
            </dd>
          </dl>
          <fieldset className="vo-cards" disabled={running || !!job}>
            <legend className="sec-label">{t("On the card of")}</legend>
            {plan.cards.map((c) => {
              const limit = plan.limit_reached;
              return (
                <label key={c.name} className={"vo-card" + (!c.allowed || limit ? " off" : "")}>
                  <input type="radio" name="account" value={c.name} checked={c.name === plan.account} onChange={() => setCard(c.name)} />
                  <b>{c.display_name}</b>
                  <span className={"small " + (!c.allowed ? "muted" : limit ? "bad" : "ok")}>
                    {!c.allowed
                      ? t("ordering switched off for this card")
                      : limit
                        ? t("daily limit reached")
                        : t("{n} of {max} orders today", { n: plan.orders_today, max: plan.max_orders })}
                  </span>
                </label>
              );
            })}
          </fieldset>
          {error ? (
            <Notice tone="bad" icon="ban">
              {error.message}
            </Notice>
          ) : null}
          {!plan.allowed || plan.limit_reached ? (
            <Notice tone="bad" icon="ban">
              {!chosen?.allowed ? t("Ordering is switched off for this card. Set VOEBB_ALLOW_ORDER=true (or per card) to allow it.") : null}
              {plan.limit_reached ? " " + t("The daily limit of {n} orders is reached.", { n: plan.max_orders }) : null}
            </Notice>
          ) : null}
          {!job
            ? plan.ordered_today.map((o) => (
                <Notice key={o.account + o.at} tone={o.account === plan.account ? "warn" : "info"} icon="package">
                  {t("Already ordered today ({who}, {time}) - it will wait on the pickup shelf at {place}.", {
                    who: o.display_name,
                    time: clock(o.at),
                    place: o.pickup_short,
                  })}
                </Notice>
              ))
            : null}
          <p className="muted small">{t("This places a real order at VÖBB (about 12 requests). It is sent once and never repeated automatically.")}</p>
          {job ? (
            <Notice
              tone={job.state === "failed" || job.state === "cancelled" ? "bad" : job.state === "done" && !result?.verified ? "warn" : "info"}
              icon={running ? "loader" : job.state === "done" && result?.verified ? "circle-check" : "info"}
            >
              {running ? t("Ordering …") : job.state === "done" ? result?.text : job.error || t("failed")}
            </Notice>
          ) : null}
          {place.error ? <Notice tone="bad">{place.error.message}</Notice> : null}
          <div className="vo-actions">
            <button className="btn" onClick={back}>
              {job && !running ? t("Back") : t("Cancel")}
            </button>
            {!job ? (
              <button
                className="btn primary"
                disabled={blocked || running}
                onClick={() => place.mutate({ item_id: plan.item_id, account: plan.account, branch: plan.pickup, dry_run: false })}
              >
                <Icon name="package" size={16} /> {t("Order")}
              </button>
            ) : null}
          </div>
        </section>
      ) : null}
    </div>
  );
}
