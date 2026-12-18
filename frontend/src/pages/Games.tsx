import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useState } from "react";
import { post } from "../api/client";
import { gamesQuery, watchedGamesQuery } from "../api/queries";
import type { Game } from "../api/types";
import { useReader } from "../hooks/reader";
import { useI18n } from "../i18n";
import { Icon } from "../ui/Icon";
import { Chip, Empty, Notice, Section, Stamp, TopBar } from "../ui/Page";
import { ReaderPicker } from "../ui/ReaderPicker";
import { shortBranch } from "./Wishlist";

/** The games index (from branch scans, 0 requests) and the reader's watch list. */
export function GamesPage() {
  const { t, nt, date } = useI18n();
  const qc = useQueryClient();
  const { reader } = useReader();
  const [platform, setPlatform] = useState("");
  const [q, setQ] = useState("");
  const [all, setAll] = useState(false);
  const { data, error, isPending } = useQuery(gamesQuery(platform, q, all));
  const watched = useQuery(watchedGamesQuery(reader));
  const watchedIds = new Set(watched.data?.games.map((g) => g.item_id));
  const watch = useMutation({
    mutationFn: ({ id, on }: { id: string; on: boolean }) =>
      post(on ? "/games/watch" : "/games/unwatch", { item_id: id, reader }),
    onSettled: () => void qc.invalidateQueries({ queryKey: ["games", "watch"] }),
  });
  const platforms = [...new Map((data?.games ?? []).map((g) => [g.platform, g.platform_label])).entries()];
  return (
    <>
      <TopBar title={t("Games")} back icon="gamepad-2" count={data?.games.length} />
      <ReaderPicker />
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
                      <Stamp tone="ok">{t("On the shelf")}</Stamp>
                    ) : g.earliest_due_date ? (
                      <span className="muted">{t("back {date}", { date: date(g.earliest_due_date) })}</span>
                    ) : (
                      <span className="muted">{t("not at your libraries")}</span>
                    )}
                    {g.on_shelf.slice(0, 2).map((c) => (
                      <span key={c.branch}>{shortBranch(c.branch)}</span>
                    ))}
                    {g.stale ? <span className="muted">{t("not checked lately")}</span> : null}
                  </span>
                </span>
                <button
                  className="icon-btn"
                  aria-label={t("Stop watching")}
                  onClick={() => watch.mutate({ id: g.item_id, on: false })}
                >
                  <Icon name="eye-off" size={17} />
                </button>
              </li>
            ))}
          </ul>
        </>
      ) : null}
      <div className="search-field">
        <Icon name="search" size={18} />
        <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder={t("Find a game")} aria-label={t("Find a game")} />
      </div>
      <div className="chips">
        <Chip active={!platform} onClick={() => setPlatform("")}>
          {t("All")}
        </Chip>
        {platforms.map(([id, label]) => (
          <Chip key={id} active={platform === id} onClick={() => setPlatform(id)}>
            {label}
          </Chip>
        ))}
        <Chip active={all} onClick={() => setAll(!all)}>
          {t("Include lent")}
        </Chip>
      </div>
      {error ? <Notice tone="bad">{error.message}</Notice> : null}
      {watch.error ? <Notice tone="bad">{watch.error.message}</Notice> : null}
      {isPending ? <div className="skeleton" style={{ height: 200, margin: 16 }} /> : null}
      {data && !data.games.length ? (
        <Empty icon="gamepad-2" title={t("No games in the index yet.")}>
          <p className="muted small">{t("The index fills from library scans.")}</p>
        </Empty>
      ) : null}
      <ul className="sheet-list">
        {data?.games.map((g) => (
          <GameRow
            key={g.platform + g.item_id}
            game={g}
            watching={watchedIds.has(g.item_id)}
            onWatch={(on) => watch.mutate({ id: g.item_id, on })}
            label={nt("{n} library", "{n} libraries", g.available_at.length)}
          />
        ))}
      </ul>
    </>
  );
}

function GameRow({ game: g, watching, onWatch, label }: { game: Game; watching: boolean; onWatch: (on: boolean) => void; label: string }) {
  const { t } = useI18n();
  return (
    <li className="row">
      <span className="row-text">
        <Link to="/item/$id" params={{ id: g.item_id }} className="row-title stretch">
          {g.title} <span className="platform">{g.platform_label}</span>
        </Link>
        <span className="row-sub">
          {g.available_at.length ? <span className="ok">{label}</span> : <span className="muted">{t("all lent")}</span>}
          {g.available_at.slice(0, 2).map((b) => (
            <span key={b}>{shortBranch(b)}</span>
          ))}
          {g.year ? <span className="muted">{g.year}</span> : null}
        </span>
      </span>
      <button
        className={"icon-btn" + (watching ? " on" : "")}
        aria-pressed={watching}
        aria-label={watching ? t("Stop watching") : t("Watch")}
        onClick={() => onWatch(!watching)}
      >
        <Icon name={watching ? "eye" : "eye-off"} size={17} />
      </button>
    </li>
  );
}
