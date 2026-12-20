import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { useState } from "react";
import { post } from "../api/client";
import { followedDetailQuery, followedQuery } from "../api/queries";
import type { Follow, FollowIn, FollowedVolume, Volume, WishAdded } from "../api/types";
import { seriesFullQuery, useAddWish } from "../api/wishlist";
import { readerName, useReader } from "../hooks/reader";
import { useI18n } from "../i18n";
import { useJobs, useStartJob } from "../jobs/JobsProvider";
import { isActive } from "../jobs/model";
import { Cover } from "../ui/Cover";
import { Icon } from "../ui/Icon";
import { Empty, Notice, Section, Stamp, TopBar } from "../ui/Page";
import { ReaderPicker } from "../ui/ReaderPicker";
import { Sheet } from "../ui/Sheet";
import { groupBySub, seriesCheckJob, volumeTag } from "./seriesModel";
import { shortBranch, ShortNames, useShortName } from "../ui/branches";
import "../styles/series.css";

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

const VOLUMES_NOTE =
  "Volumes come from the German National Library and Open Library (free); loans are marked from your cards. Checking VÖBB costs about 5 requests per volume.";

/** "Another series": name + author, like the old page's form (no request until it opens). */
function SeriesFind({ first }: { first?: boolean }) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [author, setAuthor] = useState("");
  return (
    <section className="series-find">
      <Section title={first ? t("Series") : t("Another series")} />
      <form
        className="series-find-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (name.trim()) void navigate({ to: "/series", search: { name: name.trim(), author: author.trim() || undefined } });
        }}
      >
        <label className="search-field series-name">
          <Icon name="library-big" size={17} />
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder={t("Series, e.g. Die drei !!!")} required />
        </label>
        <label className="search-field series-author">
          <Icon name="users" size={16} />
          <input value={author} onChange={(e) => setAuthor(e.target.value)} placeholder={t("Author")} />
        </label>
        <button className="btn primary">{t("Show volumes")}</button>
      </form>
      {first ? <p className="muted small pad">{t(VOLUMES_NOTE)}</p> : null}
    </section>
  );
}

/** No series picked: the ones the reader follows, each with its next volume; a search. */
function FollowedList() {
  const { t } = useI18n();
  const { reader } = useReader();
  const { data, isPending, error } = useQuery(followedQuery(reader));
  return (
    <div className="series-page">
      <TopBar title={t("Series")} back icon="list-ordered" />
      <ReaderPicker />
      <SeriesFind first />
      <Section title={t("Followed series")} />
      {error ? <Notice tone="bad">{error.message}</Notice> : null}
      {isPending ? <div className="skeleton" style={{ height: 160, margin: 16 }} /> : null}
      {data && !data.series.length ? (
        <Empty icon="list-ordered" title={t("No series followed yet.")}>
          <p className="muted small">{t("Open a series from a title (its series tag) and follow it.")}</p>
        </Empty>
      ) : null}
      <ul className="sheet-list followed-list">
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
    </div>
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

/** One volume's state in a few words with a coloured dot (old page: vol_status). */
function VolumeAvail({ v }: { v: Volume }) {
  const i18n = useI18n();
  const { t } = i18n;
  const shortBranch = useShortName();
  const due = v.earliest_due ? i18n.date(v.earliest_due) : "?";
  const tone =
    v.status === "at_your_libraries"
      ? "ok"
      : ["on_loan", "elsewhere", "all_lent"].includes(v.status)
        ? "warn"
        : v.status === "not_in_voebb"
          ? "bad"
          : "muted";
  let text: string;
  if (v.status === "on_loan") text = t("on loan ({person}), due {date}", { person: v.on_loan_by, date: due });
  else if (v.status === "at_your_libraries") text = t("on the shelf:") + " " + v.mine.map(shortBranch).join(", ");
  else if (v.status === "elsewhere")
    text =
      t("only at other libraries:") +
      " " +
      v.branches.slice(0, 3).map(shortBranch).join(", ") +
      (v.branches.length > 3 ? ` +${v.branches.length - 3}` : "");
  else if (v.status === "all_lent")
    text = t("all copies lent") + (v.earliest_due ? " · " + t("back from {date}", { date: due }) : "");
  else if (v.status === "not_in_voebb") text = t("not in VÖBB");
  else text = t("not checked yet");
  return (
    <span className={"avail " + tone}>
      <span className={"dot dot-" + tone} />
      <span className="txt">{text}</span>
    </span>
  );
}

function bookHref(v: Volume): string {
  return "/app/book?" + new URLSearchParams({ isbn: v.isbn, title: v.title, author: v.author });
}

/** The volume's title: its VÖBB record when known, else the book page (all versions). */
function VolumeLink({ v, className, children }: { v: Volume; className?: string; children: React.ReactNode }) {
  return v.item_id ? (
    <Link to="/item/$id" params={{ id: v.item_id }} className={className} viewTransition>
      {children}
    </Link>
  ) : (
    <a href={bookHref(v)} className={className}>
      {children}
    </a>
  );
}

/** ♡ for one volume: its record, or the book looked up in the background. */
function VolumeWish({ v, series, full }: { v: Volume; series: string; full?: boolean }) {
  const { t } = useI18n();
  const { reader, readers } = useReader();
  const add = useAddWish();
  const on = v.wished || add.isSuccess;
  return (
    <button
      type="button"
      className={"btn small vol-wish" + (on ? " on" : "") + (full ? " full" : "")}
      disabled={on || add.isPending}
      aria-pressed={on}
      title={add.error?.message}
      onClick={() =>
        add.mutate({
          item_id: v.item_id || undefined,
          reader,
          isbn: v.isbn,
          title: v.title,
          author: v.author,
          series: v.series || series,
          number: v.number,
        })
      }
    >
      <Icon name="heart" size={15} />
      <span className="lbl">{on ? t("Wished") : t("Wishlist")}</span>
      {full && readers.length > 1 ? <span className="for"> · {readerName(readers, reader)}</span> : null}
    </button>
  );
}

function OneSeries({ name, author }: { name: string; author: string }) {
  const i18n = useI18n();
  const { t, nt } = i18n;
  const qc = useQueryClient();
  const { reader, readers } = useReader();
  const { jobs } = useJobs();
  const checkJob = seriesCheckJob(jobs, name, reader);
  const checked = checkJob?.state === "done";
  const { data, error, isPending } = useQuery(seriesFullQuery(name, author, reader, checked));
  const followed = useQuery({
    ...followedDetailQuery(data?.follow?.series_key ?? "", reader),
    enabled: !!data?.follow,
  });
  const [settings, setSettings] = useState(false);
  const check = useStartJob<{ series: string; author: string; reader: string }>("/series/check");
  const checking = check.isPending || (checkJob && isActive(checkJob));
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
  const volumes = data?.volumes ?? [];
  const groups = groupBySub(volumes);
  const next = volumes.find((v) => v.next);
  const person = readerName(readers, reader);
  const read = volumes.filter((v) => v.read).length;
  const title = data?.series ?? name;
  return (
    <ShortNames.Provider value={data?.short ?? {}}>
      <div className="series-page">
        <TopBar
          title={title}
          back
          icon="library-big"
          sub={
            data ? (
              <span className="series-sub">
                {[
                  author,
                  nt("{n} volume", "{n} volumes", volumes.length),
                  data.preferred.length ? t("Your libraries: {branches}", { branches: data.preferred.map((b) => data.short[b] ?? shortBranch(b)).join(", ") }) : "",
                  read ? t("{person} read {n} of {total}", { person, n: read, total: volumes.length }) : "",
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </span>
            ) : author ? (
              <span className="fresh">{author}</span>
            ) : null
          }
        >
          <button className={"btn small" + (data?.follow ? " soft" : "")} onClick={() => setSettings(true)} disabled={!data}>
            <Icon name={data?.follow ? "bell-ring" : "plus"} size={15} /> {data?.follow ? t("Following") : t("Follow")}
          </button>
        </TopBar>
        <ReaderPicker />
        {error ? <Notice tone="bad">{error.message}</Notice> : null}
        {isPending ? <div className="skeleton" style={{ height: 240, margin: 16 }} /> : null}
        {data ? (
          <div className="series-actions pad">
            {data.wish_all ? (
              <button
                className="btn small primary"
                disabled={wishAll.isPending}
                onClick={() => wishAll.mutate()}
                title={t(
                  "Adds them to the wishlist of {person}, in reading order. Volumes not checked in VÖBB yet are looked up in the background.",
                  { person },
                )}
              >
                <Icon name="heart" size={15} />{" "}
                {data.wish_all_left
                  ? nt("Wish the next {n} unread volume", "Wish the next {n} unread volumes", data.wish_all)
                  : nt("Wish {n} unread volume", "Wish all {n} unread volumes", data.wish_all)}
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
        {next ? <NextVolume v={next} series={title} person={person} /> : null}
        {data && (data.unchecked || checking) ? (
          <div className="series-check pad">
            <button
              className="btn small"
              disabled={!!checking}
              onClick={() => check.mutate({ series: name, author, reader })}
            >
              <Icon name={checking ? "loader" : "search-check"} size={15} className={checking ? "spinning" : ""} />{" "}
              {checking ? t("Checking VÖBB…") : nt("Check VÖBB for {n} volume", "Check VÖBB for {n} volumes", Math.min(data.unchecked, data.cap))}
            </button>
            <span className="muted small">{t(VOLUMES_NOTE)}</span>
            {check.error ? <span className="bad small">{check.error.message}</span> : null}
            {checkJob?.state === "failed" ? <span className="bad small">{checkJob.error}</span> : null}
          </div>
        ) : null}
        {data && !volumes.length ? (
          <Empty icon="list-ordered" title={t("No volumes found for this series.")}>
            <p className="muted small">{t("No volumes found. Try the exact series name or add the author.")}</p>
          </Empty>
        ) : null}
        {groups.map(([sub, vols]) => (
          <section key={sub || "main"} className="vol-group">
            {groups.length > 1 || sub ? (
              <Section title={sub || title} right={nt("{n} volume", "{n} volumes", vols.length)} />
            ) : null}
            <ul className="sheet-list volumes">
              {vols.map((v) => (
                <VolumeRow key={v.index} v={v} series={title} state={states.get(`${v.number}|${v.title}`)} />
              ))}
            </ul>
          </section>
        ))}
        {data ? <SeriesFind /> : null}
        {data ? (
          <FollowSheet
            open={settings}
            onClose={() => setSettings(false)}
            series={data.series || name}
            author={author}
            follow={data.follow ?? null}
          />
        ) : null}
      </div>
    </ShortNames.Provider>
  );
}

/** The reader's next volume, large: cover, where it is, ♡ and "Plan a visit". */
function NextVolume({ v, series, person }: { v: Volume; series: string; person: string }) {
  const { t } = useI18n();
  const visit = v.status === "at_your_libraries" ? v.mine[0] : undefined;
  return (
    <section className="next-vol">
      <VolumeLink v={v} className="next-cov">
        <Cover cover={v.isbn || null} className="cover next-cover" />
      </VolumeLink>
      <div className="next-text">
        <span className="kicker">
          {t("Next for {person}", { person })}
          {v.series ? " · " + v.series : ""}
          {v.number !== null ? " · " + t("vol. {n}", { n: v.number }) : ""}
        </span>
        <VolumeLink v={v} className="next-title">
          {v.title}
        </VolumeLink>
        <VolumeAvail v={v} />
      </div>
      <div className="next-acts">
        {v.wished ? <Stamp tone="ink">{t("Wished")}</Stamp> : <VolumeWish v={v} series={series} full />}
        {visit ? (
          <Link to="/visit" search={{ branch: visit }} className="btn small" title={visit}>
            <Icon name="map-pin" size={15} /> <span className="lbl">{t("Plan a visit")}</span>
          </Link>
        ) : null}
      </div>
    </section>
  );
}

/** A volume with its tag: read / next / after N / wished, and where it stands. */
function VolumeRow({ v, series, state }: { v: Volume; series: string; state?: FollowedVolume }) {
  const { t } = useI18n();
  const tag = volumeTag(v, state);
  const label = tag
    ? tag.kind === "after"
      ? t("after {n}", { n: tag.after })
      : { read: t("read"), next: t("next"), on_loan: t("On loan"), wished: t("Wished") }[tag.kind]
    : "";
  const canWish = v.status !== "on_loan" && !v.read && !v.wished && !(state ? state.next : v.next);
  const tagEl = tag ? (
    <span className={"vol-tag " + tag.kind}>{v.on_loan_by && tag.kind === "on_loan" ? `${label} · ${v.on_loan_by}` : label}</span>
  ) : null;
  const watched = state?.watched ? (
    <span className="muted vol-watched">
      <Icon name="eye" size={12} /> {t("watched")}
    </span>
  ) : null;
  return (
    <li className={"row vol st-" + v.status + (v.read ? " dim" : "") + ((state ? state.next : v.next) ? " is-next" : "")}>
      <span className={"vol-no" + (tag && tag.kind !== "wished" && tag.kind !== "on_loan" ? " " + tag.kind : "")}>
        {v.number ?? "–"}
      </span>
      <VolumeLink v={v} className="vol-cov">
        <Cover cover={v.isbn || null} />
      </VolumeLink>
      <span className="row-text vol-text">
        <VolumeLink v={v} className="row-title vol-title">
          {v.title}
        </VolumeLink>
        {v.editions.length ? (
          <span className="vol-eds small">
            {t("Also at VÖBB:")}{" "}
            {v.editions.map((o, i) => (
              <span key={o.item_id}>
                <Link to="/item/$id" params={{ id: o.item_id }} title={o.title} className={o.available ? "ok" : ""}>
                  {o.media_type || t("Book")}
                </Link>
                {i < v.editions.length - 1 ? ", " : ""}
              </span>
            ))}
          </span>
        ) : null}
        <span className="row-sub vol-m">
          {tagEl}
          {watched}
          <VolumeAvail v={v} />
        </span>
      </span>
      <span className="vol-d vol-stamp">
        {tagEl}
        {watched}
      </span>
      <span className="vol-d vol-avail">
        <VolumeAvail v={v} />
      </span>
      <span className="vol-acts">{canWish ? <VolumeWish v={v} series={series} /> : null}</span>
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

