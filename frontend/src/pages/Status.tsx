/** Status: today's requests to voebb.de against the budget, the circuit breaker, voebb.de
 * latency and the daily page check, 14 days of requests, background work, recent events,
 * the build. "Check VÖBB pages now" is a job (~5 requests). */
import { useQuery } from "@tanstack/react-query";
import { leftTone, pct, statusQuery, useStartJob, type Status } from "../api/household";
import { useI18n } from "../i18n";
import { useJob } from "../jobs/JobsProvider";
import { isActive } from "../jobs/model";
import { Icon } from "../ui/Icon";
import { Notice, Stamp, TopBar } from "../ui/Page";
import { HIcon, whenText } from "./householdParts";
import "../styles/household.css";

export function StatusPage() {
  const i18n = useI18n();
  const { t, nt } = i18n;
  const { data: s, error, isPending } = useQuery(statusQuery);
  const check = useStartJob("/status/canary");
  const job = useJob("canary");
  const busy = check.isPending || (!!job && isActive(job));
  return (
    <div className="hh-page st-page">
      <TopBar
        title={
          <>
            {t("Status")} {s ? <Stamp tone={s.tone}>{s.headline}</Stamp> : null}
          </>
        }
        sub={s ? <BuildLine s={s} /> : null}
      >
        <button
          className="btn small"
          disabled={busy}
          title={t("One search and one item page, about 5 requests")}
          aria-label={t("Check VÖBB pages now")}
          onClick={() => check.mutate(undefined)}
        >
          <Icon name="rotate-cw" size={15} className={busy ? "spinning" : ""} />
          <span className="hh-wide">{t("Check VÖBB pages now")}</span>
        </button>
      </TopBar>
      {error && !s ? <Notice tone="bad">{error.message}</Notice> : null}
      {isPending && !s ? <div className="skeleton" style={{ height: 320, margin: 16 }} /> : null}
      {s ? (
        <div className="st-grid">
          <Requests s={s} />
          <section className="hh-paper st-live">
            <h2>
              <HIcon name="shield-check" size={16} />
              {t("Live lookups")}
            </h2>
            {s.circuit_open ? <Stamp tone="bad">{t("Paused")}</Stamp> : <Stamp tone="ok">{t("Running")}</Stamp>}
            <p className="muted small">
              {s.circuit_open && s.paused_until
                ? t("Paused until {time} after errors - pages show saved data.", { time: i18n.time(Date.parse(s.paused_until) / 1000) }) + " "
                : ""}
              <span className="hh-wide">
                {nt("{n} error in a row right now.", "{n} errors in a row right now.", s.failures)}{" "}
                {t("After {limit} errors in a row live lookups pause for {pause} min (doubling up to {max} h) and pages show saved data.", {
                  limit: s.threshold,
                  pause: s.pause_min,
                  max: s.max_h,
                })}
              </span>
              <span className="hh-narrow">{nt("{n} error in a row", "{n} errors in a row", s.failures)}</span>
            </p>
          </section>
          <Voebb s={s} />
          <Chart s={s} />
          <section className="hh-paper st-jobs">
            <h2>{t("Background work")}</h2>
            {s.jobs.length ? (
              <ul className="st-joblist">
                {s.jobs.map((j) => (
                  <li key={j.name}>
                    <span className={"dot st-dot " + j.tone} />
                    <b>{j.name}</b>
                    <span className="muted">
                      {j.when}
                      {j.last ? ` · ${j.last}` : ""}
                    </span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="muted">{t("Background work is switched off.")}</p>
            )}
            <p className="muted small">
              {s.notifications ? t("notifications on") : t("notifications off")}
              {s.jobs.length ? ` · ${t("background limit {n} requests a day", { n: s.background_limit })}` : ""}
            </p>
          </section>
          <section className="hh-paper st-events">
            <h2>{t("Recent events")}</h2>
            {s.events.length ? (
              <table className="st-table">
                <thead>
                  <tr>
                    <th>{t("When")}</th>
                    <th>{t("Kind")}</th>
                    <th>{t("Details")}</th>
                  </tr>
                </thead>
                <tbody>
                  {s.events.map((e, i) => (
                    <tr key={e.ts + e.kind + i}>
                      <td className="st-when">{whenText(i18n, e.ts)}</td>
                      <td>
                        <span className={"st-kind " + e.tone}>{e.kind.replace(/_/g, " ")}</span>
                      </td>
                      <td>
                        {e.account_name}
                        {e.account_name && e.detail ? " · " : ""}
                        {e.detail}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <p className="muted">{t("None yet.")}</p>
            )}
          </section>
        </div>
      ) : null}
      {s ? (
        <p className="muted small pad st-foot hh-narrow">
          voebb-gateway · <BuildLine s={s} /> ·{" "}
          <a href="https://github.com/puco/voebb-gateway" target="_blank" rel="noopener">
            {t("Source on GitHub")}
          </a>
        </p>
      ) : null}
    </div>
  );
}

function BuildLine({ s }: { s: Status }) {
  const { t } = useI18n();
  return (
    <>
      {t("Version")}{" "}
      <a href={s.build.url} target="_blank" rel="noopener">
        <code>{s.build.label}</code>
      </a>
      {s.build.built_text ? ` · ${t("built {when}", { when: s.build.built_text })}` : ""}
      <span className="hh-wide"> · {t("up for {duration}", { duration: s.uptime })}</span>
    </>
  );
}

function Requests({ s }: { s: Status }) {
  const { t } = useI18n();
  const r = 15.9;
  const circ = 99.9;
  const fg = s.budget ? (circ * s.interactive) / s.budget : 0;
  const bg = s.budget ? (circ * s.background_used) / s.budget : 0;
  const tone = leftTone(s);
  return (
    <section className="hh-paper st-requests">
      <div className="st-donut hh-wide" aria-hidden="true">
        <svg viewBox="0 0 36 36">
          <circle className="track" cx="18" cy="18" r={r} />
          <circle className="seg-bg" cx="18" cy="18" r={r} strokeDasharray={`${bg.toFixed(2)} ${circ}`} strokeDashoffset={(-fg).toFixed(2)} />
          <circle className="seg-fg" cx="18" cy="18" r={r} strokeDasharray={`${fg.toFixed(2)} ${circ}`} />
        </svg>
        <div className="st-donut-num">
          <b>{s.used}</b>
          <small>{t("of {budget}", { budget: s.budget })}</small>
        </div>
      </div>
      <div className="st-req-text">
        <h2 className="hh-wide">{t("Requests to voebb.de today")}</h2>
        <p className="st-big hh-narrow">
          <b>{s.used}</b> {t("of {budget} requests today", { budget: s.budget })}
          <span className={"st-left " + tone}>{t("{n} left", { n: s.remaining })}</span>
        </p>
        <div className="st-meter hh-narrow" aria-hidden="true">
          <span className="fg" style={{ width: `${pct(s.interactive, s.budget)}%` }} />
          <span className="bg" style={{ width: `${pct(s.background_used, s.budget)}%` }} />
          <i className="limit" style={{ left: `${pct(s.background_limit, s.budget)}%` }} title={t("background limit")} />
        </div>
        <ul className="st-legend">
          <li>
            <span className="st-key fg" />
            {t("{n} interactive (web, Claude, HA)", { n: s.interactive })}
          </li>
          <li>
            <span className="st-key bg" />
            {t("{n} background (poller) · limit {limit}", { n: s.background_used, limit: s.background_limit })}
          </li>
          <li className="hh-wide">
            <span className="st-key rest" />
            {t("{n} left until midnight", { n: s.remaining })}
          </li>
        </ul>
      </div>
    </section>
  );
}

function Voebb({ s }: { s: Status }) {
  const i18n = useI18n();
  const { t, nt } = i18n;
  const c = s.canary;
  const failed = !!c && !c.ok && !c.skipped;
  return (
    <section className="hh-paper st-voebb">
      <h2>
        <HIcon name="globe" size={16} />
        voebb.de
      </h2>
      <span className="hh-narrow">
        {failed ? <Stamp tone="bad">{t("Check failed")}</Stamp> : s.circuit_open ? <Stamp tone="warn">{t("Paused")}</Stamp> : <Stamp tone="ok">{t("Reachable")}</Stamp>}
      </span>
      <dl className="st-kv">
        <dt>{t("Last request")}</dt>
        <dd>{s.last_request_at ? whenText(i18n, s.last_request_at) : "–"}</dd>
        <dt>{t("Response time")}</dt>
        <dd>
          {s.latency_samples ? (
            <>
              {t("median {median} · p95 {p95}", { median: s.latency_median, p95: s.latency_p95 })}
              <small className="muted">{nt("last {n} request", "last {n} requests", s.latency_samples)}</small>
            </>
          ) : (
            <span className="muted">{t("no requests since the gateway started")}</span>
          )}
        </dd>
        <dt>{t("Daily page check")}</dt>
        <dd>
          {!c ? (
            <span className="muted">{t("not run yet")}</span>
          ) : c.ok ? (
            <>
              <span className="ok">{t("OK")}</span> · {whenText(i18n, c.at)}
            </>
          ) : c.skipped ? (
            <>
              <span className="muted">
                {t("skipped")} ({c.error})
              </span>{" "}
              · {whenText(i18n, c.at)}
            </>
          ) : (
            <>
              <span className="bad">{c.error}</span> · {whenText(i18n, c.at)}
            </>
          )}
        </dd>
        <dt>{t("Cards cached")}</dt>
        <dd>
          {s.cards_cached
            .map((x) => `${x.display_name} ${x.age_minutes !== null && x.age_minutes !== undefined ? t("{n} min", { n: x.age_minutes }) : "–"}`)
            .join(" · ")}
        </dd>
      </dl>
    </section>
  );
}

function Chart({ s }: { s: Status }) {
  const { t } = useI18n();
  return (
    <section className="hh-paper st-chart">
      <h2>
        {t("Requests per day")} <span className="muted small">{t("last 14 days · full height = daily budget")}</span>
      </h2>
      <div className="st-bars" role="img" aria-label={t("Requests per day")}>
        {s.days.map((d, i) => (
          <div
            key={d.date}
            className={"st-bar" + (i === s.days.length - 1 ? " today" : "")}
            title={`${d.date}: ${t("{n} interactive, {m} background", { n: d.requests - d.background, m: d.background })}`}
          >
            <div className="col">
              <span className="bg" style={{ height: `${d.bg_pct}%` }} />
              <span className="fg" style={{ height: `${d.fg_pct}%` }} />
            </div>
            <small>{d.label}</small>
          </div>
        ))}
      </div>
      <p className="muted small st-legend-row">
        <span className="st-key fg" /> {t("interactive")} · <span className="st-key bg" /> {t("background (poller)")}
      </p>
    </section>
  );
}
