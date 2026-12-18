import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useSearch } from "@tanstack/react-router";
import { useState } from "react";
import { api, post } from "../api/client";
import { followedDetailQuery, followedQuery, seriesQuery } from "../api/queries";
import type { Follow, FollowIn, FollowedVolume, Series, Volume, WishAdded } from "../api/types";
import { useReader } from "../hooks/reader";
import { useI18n } from "../i18n";
import { Icon } from "../ui/Icon";
import { Empty, Notice, Section, Stamp, TopBar } from "../ui/Page";
import { ReaderPicker } from "../ui/ReaderPicker";
import { Sheet } from "../ui/Sheet";
import { shortBranch } from "./Wishlist";

export type SeriesSearch = { name?: string; author?: string };

export function validateSeriesSearch(s: Record<string, unknown>): SeriesSearch {
  return {
    name: typeof s.name === "string" && s.name ? s.name : undefined,
    author: typeof s.author === "string" && s.author ? s.author : undefined,
  };
}

export function SeriesPage() {
  const params = useSearch({ strict: false }) as SeriesSearch;
  return params.name ? <OneSeries name={params.name} author={params.author ?? ""} /> : <FollowedList />;
}

/** No series picked: the ones the reader follows, each with its next volume. */
function FollowedList() {
  const { t } = useI18n();
  const { reader } = useReader();
  const { data, isPending, error } = useQuery(followedQuery(reader));
  return (
    <>
      <TopBar title={t("Series")} back icon="list-ordered" />
      <ReaderPicker />
      {error ? <Notice tone="bad">{error.message}</Notice> : null}
      {isPending ? <div className="skeleton" style={{ height: 160, margin: 16 }} /> : null}
      {data && !data.series.length ? (
        <Empty icon="list-ordered" title={t("No series followed yet.")}>
          <p className="muted small">{t("Open a series from a title (its series tag) and follow it.")}</p>
        </Empty>
      ) : null}
      <ul className="sheet-list">
        {data?.series.map((s) => (
          <li key={s.follow.series_key}>
            <Link to="/series" search={{ name: s.follow.name, author: s.follow.author || undefined }} className="row">
              <span className="row-text">
                <span className="row-title">{s.series}</span>
                <span className="row-sub">
                  {s.follow.in_order ? <span>{t("in order")}</span> : null}
                  {s.next_volume ? (
                    <span>
                      {t("next: {title}", {
                        title: (s.next_volume.number !== null ? s.next_volume.number + ". " : "") + s.next_volume.title,
                      })}
                    </span>
                  ) : (
                    <span className="muted">{statusText(s.status, t)}</span>
                  )}
                  {s.next_volume ? <VolumeStatus status={s.next_volume.status} branches={s.next_volume.branches} /> : null}
                </span>
              </span>
              <Icon name="chevron-right" size={18} className="muted" />
            </Link>
          </li>
        ))}
      </ul>
    </>
  );
}

function statusText(status: string, t: (m: string) => string): string {
  if (status === "complete") return t("all read");
  if (status === "no_volumes") return t("no volumes known");
  if (status === "no_numbered_unread") return t("no numbered volume left");
  return status;
}

function VolumeStatus({ status, branches }: { status: string; branches: string[] }) {
  const { t } = useI18n();
  switch (status) {
    case "on_loan":
      return <Stamp tone="brand">{t("On loan")}</Stamp>;
    case "at_your_libraries":
      return (
        <span className="ok">
          {t("on the shelf")}
          {branches.length ? ": " + branches.map(shortBranch).slice(0, 2).join(", ") : ""}
        </span>
      );
    case "elsewhere":
      return <span>{t("on a shelf elsewhere")}</span>;
    case "all_lent":
      return <span className="muted">{t("all lent")}</span>;
    case "not_in_voebb":
      return <span className="muted">{t("not in VÖBB")}</span>;
    default:
      return <span className="muted">{t("not checked")}</span>;
  }
}

function OneSeries({ name, author }: { name: string; author: string }) {
  const { t, nt } = useI18n();
  const qc = useQueryClient();
  const { reader } = useReader();
  const query = seriesQuery(name, author, reader);
  const { data, error, isPending } = useQuery(query);
  const followed = useQuery({
    ...followedDetailQuery(data?.follow?.series_key ?? "", reader),
    enabled: !!data?.follow,
  });
  const [settings, setSettings] = useState(false);
  const check = useMutation({
    mutationFn: () => api<Series>(`/series?${new URLSearchParams({ name, author, reader, check: "true" })}`),
    onSuccess: (fresh) => qc.setQueryData(query.queryKey, fresh),
  });
  const wishAll = useMutation<WishAdded, Error, void>({
    mutationFn: () => post<WishAdded>("/series/wish-all", { series: name, author, reader }),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ["series"] });
      void qc.invalidateQueries({ queryKey: ["wishlist"] });
    },
  });
  // in-order states (next, after N, watched) come from the follow, when there is one
  const states = new Map<string, FollowedVolume>();
  for (const v of followed.data?.volumes ?? []) states.set(`${v.number}|${v.title}`, v);
  const groups = groupBySub(data?.volumes ?? []);
  return (
    <>
      <TopBar title={data?.series ?? name} back icon="list-ordered" sub={author ? <span className="fresh">{author}</span> : null}>
        <button className={"btn small" + (data?.follow ? " soft" : "")} onClick={() => setSettings(true)} disabled={!data}>
          <Icon name={data?.follow ? "bell-ring" : "plus"} size={15} /> {data?.follow ? t("Following") : t("Follow")}
        </button>
      </TopBar>
      <ReaderPicker />
      {error ? <Notice tone="bad">{error.message}</Notice> : null}
      {isPending ? <div className="skeleton" style={{ height: 240, margin: 16 }} /> : null}
      {data ? (
        <div className="series-actions pad">
          <button className="btn small primary" disabled={!data.wish_all || wishAll.isPending} onClick={() => wishAll.mutate()}>
            <Icon name="heart" size={15} /> {nt("Wish {n} unread", "Wish all {n} unread", data.wish_all)}
          </button>
          {data.unchecked ? (
            <button className="btn small" disabled={check.isPending} onClick={() => check.mutate()}>
              <Icon name={check.isPending ? "loader" : "search-check"} size={15} className={check.isPending ? "spinning" : ""} />{" "}
              {t("Check VÖBB ({n} volumes at most)", { n: Math.min(data.unchecked, data.cap) })}
            </button>
          ) : null}
          {wishAll.data ? (
            <p className="small ok">
              {nt("{n} title added.", "{n} titles added.", wishAll.data.added)}
              {wishAll.data.capped ? " " + nt("{n} more next time.", "{n} more next time.", wishAll.data.capped) : ""}
            </p>
          ) : null}
          {followed.data?.suggest_in_order && !data.follow?.in_order ? (
            <p className="small muted">{t("Looks like this series is read in order - turn that on in Follow.")}</p>
          ) : null}
        </div>
      ) : null}
      {data && !data.volumes.length ? <Empty icon="list-ordered" title={t("No volumes found for this series.")} /> : null}
      {groups.map(([sub, vols]) => (
        <section key={sub || "main"}>
          {groups.length > 1 || sub ? <Section title={sub || data?.series || name} /> : null}
          <ul className="sheet-list volumes">
            {vols.map((v) => (
              <VolumeRow key={v.index} v={v} state={states.get(`${v.number}|${v.title}`)} />
            ))}
          </ul>
        </section>
      ))}
      {data ? (
        <FollowSheet
          open={settings}
          onClose={() => setSettings(false)}
          series={data.series || name}
          author={author}
          follow={data.follow ?? null}
        />
      ) : null}
    </>
  );
}

function groupBySub(volumes: Volume[]): [string, Volume[]][] {
  const out = new Map<string, Volume[]>();
  for (const v of volumes) out.set(v.series, [...(out.get(v.series) ?? []), v]);
  return [...out];
}

/** A volume with its tag: read / next / after N / wished, and where it stands. */
function VolumeRow({ v, state }: { v: Volume; state?: FollowedVolume }) {
  const { t } = useI18n();
  const next = state ? state.next : v.next;
  const after = state?.after;
  const tag = v.read
    ? ["read", t("read")]
    : next
      ? ["next", t("next")]
      : after
        ? ["after", t("after {n}", { n: after })]
        : null;
  const body = (
    <>
      <span className={"vol-no" + (tag ? " " + tag[0] : "")}>{v.number ?? "–"}</span>
      <span className="row-text">
        <span className="row-title">{v.title}</span>
        <span className="row-sub">
          {tag ? <span className={"vol-tag " + tag[0]}>{tag[1]}</span> : null}
          {v.wished ? (
            <span className="brand">
              <Icon name="heart" size={12} /> {t("wished")}
            </span>
          ) : null}
          {state?.watched ? (
            <span className="muted">
              <Icon name="eye" size={12} /> {t("watched")}
            </span>
          ) : null}
          <VolumeStatus status={v.status} branches={v.branches} />
          {v.on_loan_by ? <span className="muted">{v.on_loan_by}</span> : null}
        </span>
      </span>
    </>
  );
  return (
    <li className={"row" + (v.read ? " dim" : "")}>
      {v.item_id ? (
        <Link to="/item/$id" params={{ id: v.item_id }} className="row-main" viewTransition>
          {body}
        </Link>
      ) : (
        <div className="row-main">{body}</div>
      )}
    </li>
  );
}

/** Follow settings (design "Series · Follow"): read in order, how many next volumes to
 * watch, notifications; unfollow. Data only - nothing per series. */
function FollowSheet({
  open,
  onClose,
  series,
  author,
  follow,
}: {
  open: boolean;
  onClose: () => void;
  series: string;
  author: string;
  follow: Follow | null;
}) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const { reader } = useReader();
  const [draft, setDraft] = useState<FollowIn>(() => ({
    series,
    author: author || null,
    reader,
    in_order: follow?.in_order ?? false,
    watch_ahead: follow?.watch_ahead ?? 1,
    notify_shelf: follow?.notify_shelf ?? true,
    notify_new: follow?.notify_new ?? true,
  }));
  const done = () => {
    void qc.invalidateQueries({ queryKey: ["series"] });
    onClose();
  };
  const save = useMutation({ mutationFn: () => post<Follow>("/series/follow", { ...draft, reader }), onSuccess: done });
  const drop = useMutation({
    mutationFn: () => post("/series/unfollow", { key: follow?.series_key ?? "", reader }),
    onSuccess: done,
  });
  const toggle = (key: "in_order" | "notify_shelf" | "notify_new", label: string, hint: string) => (
    <label className="switch-row">
      <span>
        <b>{label}</b>
        <small>{hint}</small>
      </span>
      <input type="checkbox" role="switch" checked={!!draft[key]} onChange={(e) => setDraft({ ...draft, [key]: e.target.checked })} />
    </label>
  );
  return (
    <Sheet open={open} onClose={onClose} label={t("Follow")} title={<h2>{t("Follow {series}", { series })}</h2>}>
      <div className="follow-form">
        {toggle("in_order", t("Read in order"), t("Only the next volumes matter; later ones wait."))}
        {draft.in_order ? (
          <label className="switch-row">
            <span>
              <b>{t("Watch ahead")}</b>
              <small>{t("How many next volumes to watch.")}</small>
            </span>
            <span className="stepper">
              <button type="button" className="icon-btn" aria-label="-" onClick={() => setDraft({ ...draft, watch_ahead: Math.max(1, (draft.watch_ahead ?? 1) - 1) })}>
                –
              </button>
              <b>{draft.watch_ahead}</b>
              <button type="button" className="icon-btn" aria-label="+" onClick={() => setDraft({ ...draft, watch_ahead: Math.min(10, (draft.watch_ahead ?? 1) + 1) })}>
                +
              </button>
            </span>
          </label>
        ) : null}
        {toggle("notify_shelf", t("Tell me when it is on the shelf"), t("At your libraries."))}
        {toggle("notify_new", t("Tell me about new volumes"), t("When a new volume appears."))}
        {save.error || drop.error ? <Notice tone="bad">{(save.error ?? drop.error)!.message}</Notice> : null}
        <div className="sheet-actions">
          <button className="btn primary" disabled={save.isPending} onClick={() => save.mutate()}>
            {follow ? t("Save") : t("Follow")}
          </button>
          {follow ? (
            <button className="btn danger" disabled={drop.isPending} onClick={() => drop.mutate()}>
              {t("Unfollow")}
            </button>
          ) : null}
        </div>
      </div>
    </Sheet>
  );
}
