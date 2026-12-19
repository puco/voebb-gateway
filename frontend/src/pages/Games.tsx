import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useState } from "react";
import { post } from "../api/client";
import { watchedGamesQuery } from "../api/queries";
import {
  gamesIndexQuery,
  gamesLiveQuery,
  platformBadge,
  platformKind,
  useStartJob,
  type GameCard,
  type GameCopy,
} from "../api/visit";
import { useReader } from "../hooks/reader";
import { useI18n, type I18n } from "../i18n";
import { useJobs } from "../jobs/JobsProvider";
import { isActive } from "../jobs/model";
import { Icon } from "../ui/Icon";
import { Chip, Empty, Notice, Section, Stamp, TopBar } from "../ui/Page";
import { ReaderPicker } from "../ui/ReaderPicker";
import { WishHeart } from "../ui/WishHeart";
import { shortBranch } from "./Wishlist";
import "../styles/games.css";

/** The games index (from library scans, 0 requests): filters, covers, where each copy
 * stands; "Search VÖBB" for games outside the index; the libraries with their scans
 * (Rescan = job scan_games); the reader's watch list. */
export function GamesPage() {
  const i18n = useI18n();
  const { t, nt } = i18n;
  const qc = useQueryClient();
  const { reader } = useReader();
  const [platform, setPlatform] = useState("");
  const [branch, setBranch] = useState("");
  const [q, setQ] = useState("");
  const [all, setAll] = useState(false);
  const [live, setLive] = useState("");
  const query = q.trim();
  const { data, error, isPending } = useQuery(gamesIndexQuery({ platform, q: query, branch, all }));
  const catalogue = useQuery(gamesLiveQuery(live, !!live && live === query));
  const watched = useQuery(watchedGamesQuery(reader));
  const watchedIds = new Set(watched.data?.games.map((g) => g.item_id));
  const watch = useMutation({
    mutationFn: ({ id, on }: { id: string; on: boolean }) => post(on ? "/games/watch" : "/games/unwatch", { item_id: id, reader }),
    onSettled: () => void qc.invalidateQueries({ queryKey: ["games", "watch"] }),
  });
  const games = data?.games ?? [];
  const shown = platform ? data?.platforms.filter((p) => p.code === platform) : data?.platforms;
  return (
    <div className="gm-page">
      <TopBar
        title={t("Console games")}
        back
        icon="gamepad-2"
        count={data?.n_games}
        sub={
          data ? (
            <>
              {nt("{n} game", "{n} games", data.n_games)} · {(shown ?? []).map((p) => p.label).join(", ")}
              {data.n_shelf ? " · " + nt("{n} on the shelf now", "{n} on the shelf now", data.n_shelf) : ""}
              {" · " + t("Games are lent for 4 weeks at the service desk.")}
            </>
          ) : undefined
        }
      />
      <ReaderPicker />
      <div className="gm-toolbar">
        <div className="search-field gm-q">
          <Icon name="search" size={18} />
          <input
            type="search"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder={t("Search games")}
            aria-label={t("Search games")}
            enterKeyHint="search"
          />
        </div>
        {(data?.branches.length ?? 0) > 1 ? (
          <select className="gm-branch" aria-label={t("Library")} value={branch} onChange={(e) => setBranch(e.target.value)}>
            <option value="">{t("all my libraries")}</option>
            {data!.branches.map((b) => (
              <option key={b.branch} value={b.branch}>
                {b.short}
              </option>
            ))}
          </select>
        ) : null}
      </div>
      <div className="chips gm-chips">
        {(data?.platforms.length ?? 0) > 1 ? (
          <>
            <Chip active={!platform} onClick={() => setPlatform("")}>
              <Icon name="gamepad" size={14} /> {t("my consoles")}
            </Chip>
            {data!.platforms.map((p) => (
              <Chip key={p.code} active={platform === p.code} onClick={() => setPlatform(p.code)}>
                <span className={"gm-pdot " + platformKind(p.code)} />
                {p.label}
              </Chip>
            ))}
            <span className="gm-sep" aria-hidden="true" />
          </>
        ) : null}
        <Chip active={!all} onClick={() => setAll(false)}>
          <Icon name="circle-check" size={14} /> {t("On the shelf")}
        </Chip>
        <Chip active={all} onClick={() => setAll(true)}>
          {t("All")}
        </Chip>
      </div>
      {error ? <Notice tone="bad">{error.message}</Notice> : null}
      {watch.error ? <Notice tone="bad">{watch.error.message}</Notice> : null}
      <div className="gm-layout">
        <div className="gm-main">
          {isPending ? <div className="skeleton" style={{ height: 200, margin: 16 }} /> : null}
          {games.length ? (
            <div className="gm-grid">
              {games.map((g) => (
                <GameTile
                  key={g.platform + g.item_id}
                  game={g}
                  watching={g.item_ids.some((id) => watchedIds.has(id))}
                  onWatch={(on) => watch.mutate({ id: g.item_id, on })}
                />
              ))}
            </div>
          ) : data ? (
            <Empty icon="gamepad-2" title={emptyText(data.branches.length > 0, query, all, i18n)} />
          ) : null}
          {query.length >= 2 && live !== query ? (
            <div className="gm-missing">
              <Icon name="globe" size={20} />
              <div className="grow">
                <b>{t("Missing a game?")}</b>
                <p className="muted small">{t("The index only covers the libraries in it. One live catalogue search covers all of VÖBB.")}</p>
              </div>
              <button className="btn soft" title={t("one catalogue search for console games, about 3-9 requests")} onClick={() => setLive(query)}>
                <Icon name="search" size={15} /> {t("Search VÖBB for '{q}'", { q: query })}
              </button>
            </div>
          ) : null}
          {live && live === query ? (
            <section className="gm-live">
              <Section title={`${t("At VÖBB")} · ${catalogue.data?.hits.length ?? "…"}`} />
              {catalogue.isPending ? <div className="skeleton" style={{ height: 80, margin: 16 }} /> : null}
              {catalogue.error ? <Notice tone="bad">{catalogue.error.message}</Notice> : null}
              {catalogue.data && !catalogue.data.hits.length ? <Empty icon="search-x" title={t("Nothing found.")} /> : null}
              {catalogue.data?.hits.length ? (
                <>
                  <ul className="sheet-list">
                    {catalogue.data.hits.map((h) => (
                      <li className="row gm-hit" key={h.item_id}>
                        <Icon name="gamepad-2" size={18} className="muted" />
                        <span className="row-text">
                          <Link to="/item/$id" params={{ id: h.item_id }} className="row-title stretch">
                            {h.title}
                          </Link>
                          {h.copies ? (
                            <Places copies={h.copies} />
                          ) : (
                            <span className="row-sub">
                              {h.platform ? <span>{h.platform}</span> : null}
                              <span className={h.available ? "ok" : ""}>{h.availability}</span>
                            </span>
                          )}
                        </span>
                        <WishHeart target={{ item_id: h.item_id, title: h.title }} wishedBy={[]} />
                      </li>
                    ))}
                  </ul>
                  <p className="muted small pad">{t("Libraries are shown for the first hits; open a game for the others.")}</p>
                </>
              ) : null}
            </section>
          ) : null}
        </div>
        <aside className="gm-aside">
          <Section title={t("Libraries in the index")} />
          {data?.branches.length ? (
            <ul className="sheet-list">
              {data.branches.map((b) => (
                <ScanRow key={b.branch} branch={b.branch} short={b.short} scannedAt={b.scanned_at ?? null} games={b.games} error={b.error ?? null} />
              ))}
            </ul>
          ) : (
            <p className="muted pad">{t("None yet.")}</p>
          )}
          {watched.data?.games.length ? (
            <>
              <Section title={`${t("Watching")} · ${watched.data.games.length}`} />
              <ul className="sheet-list">
                {watched.data.games.map((g) => (
                  <li className="row" key={g.item_id}>
                    <span className="row-text">
                      <Link to="/item/$id" params={{ id: g.item_id }} className="row-title stretch">
                        {g.title}
                      </Link>
                      <span className="row-sub">
                        {g.on_shelf.length ? (
                          <span className="ok">{t("On the shelf at: {branches}", { branches: g.on_shelf.map((c) => shortBranch(c.branch)).join(", ") })}</span>
                        ) : g.earliest_due_date ? (
                          <span className="muted">{t("back {date}", { date: i18n.date(g.earliest_due_date) })}</span>
                        ) : (
                          <span className="muted">{t("lent")}</span>
                        )}
                        {g.stale ? <span className="muted">{t("not checked lately")}</span> : null}
                      </span>
                    </span>
                    <button className="icon-btn" aria-label={t("Stop watching")} title={t("Stop watching")} onClick={() => watch.mutate({ id: g.item_id, on: false })}>
                      <Icon name="eye-off" size={17} />
                    </button>
                  </li>
                ))}
              </ul>
            </>
          ) : null}
          <p className="muted small pad">
            {t(
              "Your preferred libraries are scanned weekly. A Switch, Switch OLED or Lite plays Switch games only; Switch 2 titles are listed when VOEBB_GAME_PLATFORMS includes switch2.",
            )}
          </p>
          {data?.igdb_credit ? (
            <p className="muted small pad">
              <a href="https://www.igdb.com" rel="noopener noreferrer" target="_blank">
                {t("Game covers: IGDB.com")}
              </a>
            </p>
          ) : null}
        </aside>
      </div>
    </div>
  );
}

export function emptyText(indexed: boolean, q: string, all: boolean, { t }: Pick<I18n, "t">): string {
  if (q) return t("No game in the index matches '{q}'.", { q });
  if (!indexed)
    return t("The games index is still empty: your libraries are scanned in the background (one library at a time, during opening hours).");
  return all ? t("Nothing found.") : t("No games on the shelf right now.");
}

function ScanRow({ branch, short, scannedAt, games, error }: { branch: string; short: string; scannedAt: number | null; games: number; error: string | null }) {
  const i18n = useI18n();
  const { t, nt } = i18n;
  const { jobs } = useJobs();
  const rescan = useStartJob<{ branch: string }>("/games/refresh");
  const running = jobs.some((j) => j.kind === "scan_games" && j.args?.branch === branch && isActive(j));
  const done = rescan.data ? jobs.find((j) => j.id === rescan.data!.id) : undefined;
  return (
    <li className="row gm-lib">
      <span className="row-text">
        <b title={branch}>{short}</b>
        <span className="row-sub">
          <span>{scannedAt ? t("scanned {when}", { when: agoText(scannedAt, i18n) }) : t("not scanned yet")}</span>
          {error ? <span className="warn">{error}</span> : null}
          {done?.state === "failed" ? <span className="warn">{done.error}</span> : null}
        </span>
      </span>
      <span className="muted small">{nt("{n} game", "{n} games", games)}</span>
      <button
        className="icon-btn"
        title={`${t("Rescan")} · ${t("At most once a day per library")}`}
        aria-label={t("Rescan")}
        disabled={running || rescan.isPending}
        onClick={() => rescan.mutate({ branch })}
      >
        <Icon name="rotate-cw" size={16} className={running ? "spinning" : ""} />
      </button>
    </li>
  );
}

function agoText(ts: number, { t, nt }: I18n): string {
  const mins = Math.max(0, Math.round((Date.now() / 1000 - ts) / 60));
  if (mins < 60) return nt("{n} minute ago", "{n} minutes ago", mins);
  if (mins < 48 * 60) return nt("{n} hour ago", "{n} hours ago", Math.floor(mins / 60));
  return mins ? nt("{n} day ago", "{n} days ago", Math.floor(mins / 1440)) : t("just now");
}

function Places({ copies }: { copies: GameCopy[] }) {
  const i18n = useI18n();
  const { t } = i18n;
  const today = new Date().toISOString().slice(0, 10);
  return (
    <ul className="gm-places">
      {copies.map((c, i) => (
        <li key={i} className={c.available ? "on" : "off"}>
          <span className={"dot " + (c.available ? "gm-ok" : "gm-off")} />
          {c.shelf_mark ? <span className="sig">{c.shelf_mark}</span> : null}
          <span>
            {c.short}
            {c.location ? " · " + c.location : ""}
            {c.due && !c.available ? (
              <>
                {" · "}
                <span className={c.due < today ? "bad" : ""}>{t("lent until {date}", { date: i18n.date(c.due) })}</span>
              </>
            ) : null}
          </span>
        </li>
      ))}
    </ul>
  );
}

function GameTile({ game: g, watching, onWatch }: { game: GameCard; watching: boolean; onWatch: (on: boolean) => void }) {
  const { t } = useI18n();
  const [broken, setBroken] = useState(false);
  const here = g.available_at.length > 0;
  const kind = platformKind(g.platform);
  const src = g.cover ? `/web/cover/${encodeURIComponent(g.cover)}?missing=404` : g.ean_cover ? `/web/game-cover/${g.ean}` : "";
  return (
    <article className={"gm-card" + (here ? "" : " is-off")}>
      <Link to="/item/$id" params={{ id: g.item_id }} className={"gm-tile " + kind} tabIndex={-1} aria-hidden="true">
        <Icon name="gamepad-2" size={26} />
        {src && !broken ? <img src={src} alt="" loading="lazy" onError={() => setBroken(true)} /> : null}
        <span className={"gm-badge " + kind}>{platformBadge(g.platform_label)}</span>
      </Link>
      <div className="gm-body">
        <div className="gm-top">
          <Link to="/item/$id" params={{ id: g.item_id }} className="gm-title">
            {g.title}
          </Link>
          <WishHeart target={{ item_id: g.item_id, title: g.title }} wishedBy={g.wished_by} />
          <button
            className={"icon-btn" + (watching ? " on" : "")}
            aria-pressed={watching}
            aria-label={watching ? t("Stop watching") : t("Watch")}
            title={watching ? t("Stop watching") : t("Watch")}
            onClick={() => onWatch(!watching)}
          >
            <Icon name={watching ? "eye" : "eye-off"} size={17} />
          </button>
        </div>
        <div className="gm-meta">
          {here ? <Stamp tone="ok">{t("On the shelf")}</Stamp> : <Stamp tone="ink">{t("All lent")}</Stamp>}
          <span className="muted small">
            {g.platform_label}
            {g.year ? " · " + g.year : ""}
          </span>
        </div>
        <Places
          copies={g.places.flatMap((p) =>
            p.copies.length ? p.copies : [{ branch: p.branch, short: p.short, available: p.available, location: "", shelf_mark: "", due: null }],
          )}
        />
      </div>
    </article>
  );
}
