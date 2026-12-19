import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { createContext, useContext, useState, useSyncExternalStore, type ReactNode } from "react";
import type { Job, Reader, Wish } from "../api/types";
import {
  parsePick,
  useAddWish,
  useBulkWish,
  useRemoveWish,
  useStartJob,
  useSwitchEdition,
  wishlistFullQuery,
  type BulkOut,
} from "../api/wishlist";
import { useFlash } from "../hooks/flash";
import { readerName, useReader } from "../hooks/reader";
import { useI18n, type I18n } from "../i18n";
import { useJob, useJobs } from "../jobs/JobsProvider";
import { isActive } from "../jobs/model";
import { Cover, mediaIcon } from "../ui/Cover";
import { Icon } from "../ui/Icon";
import { Chip, Empty, Notice, Stamp, TopBar } from "../ui/Page";
import { Sheet } from "../ui/Sheet";
import { SwipeRow } from "../ui/SwipeRow";
import {
  byReader,
  byStatus,
  checkKey,
  checkResult,
  groupByReader,
  recentlyFinished,
  sortWishes,
  statusCounts,
  WISH_SORTS,
  type StatusFilter,
  type WishSort,
} from "./wishlistModel";
import "../styles/wishlist.css";

type View = "list" | "cards";

/** A choice remembered in this browser (view, sort), like the old page's session. */
function useStored<T extends string>(key: string, allowed: readonly T[], fallback: T): [T, (v: T) => void] {
  const value = useSyncExternalStore(
    (fn) => {
      window.addEventListener("storage", fn);
      return () => window.removeEventListener("storage", fn);
    },
    () => localStorage.getItem(key) ?? "",
  );
  const set = (v: T) => {
    localStorage.setItem(key, v);
    window.dispatchEvent(new StorageEvent("storage", { key }));
  };
  return [(allowed as readonly string[]).includes(value) ? (value as T) : fallback, set];
}

export function WishlistPage() {
  const i18n = useI18n();
  const { t, nt } = i18n;
  const { data, isPending, error } = useQuery(wishlistFullQuery);
  const { readers } = useReader();
  const { jobs } = useJobs();
  const [who, setWho] = useState("");
  const [filter, setFilter] = useState<StatusFilter>("");
  const [view, setView] = useStored<View>("voebb-wishlist-view", ["list", "cards"], "list");
  const [sort, setSort] = useStored<WishSort>("voebb-wishlist-sort", WISH_SORTS, "added");
  const [adding, setAdding] = useState(false);
  const check = useStartJob<{ reader: string }>("/wishlist/check");
  const mine = job(useJob(checkKey(who)));
  const running = jobs.find((j) => j.kind === "check_wishes" && j.key.startsWith("wishlist:") && isActive(j));
  const all = data?.rows ?? [];
  const rows = byReader(all, who);
  const counts = statusCounts(rows);
  const shown = sortWishes(byStatus(rows, filter), sort, i18n.lang);
  const groups = groupByReader(readers, shown);
  const many = readers.length > 1;
  const flash = useFlash(all, wishKey, (w) => w.status);
  const lit = (w: Wish) => flash.has(wishKey(w)) && (w.status === "shelf" || w.status === "magazin");
  const people = new Set(all.map((w) => w.reader)).size;
  const startCheck = () => check.mutate({ reader: who });
  const checkTitle = t("About 2 VÖBB requests per title, at most {n} titles", { n: data?.checks ?? 40 });
  return (
    <ShortNames.Provider value={data?.short ?? {}}>
      <div className="wl-page">
        <TopBar
          title={t("Wishlist")}
          count={data ? rows.length : undefined}
          sub={
            <>
              <span className="fresh wl-fresh">
                {running
                  ? t("checking ... {done} of {total}", { done: running.done, total: running.total })
                  : data?.oldest_check
                    ? t("oldest check {ago}", { ago: agoText(data.oldest_check, i18n) })
                    : ""}
              </span>
              {data ? (
                <span className="wl-sum">
                  {nt("{n} wish", "{n} wishes", all.length)}
                  {people > 1 ? " · " + nt("for {n} reader", "for {n} readers", people) : ""}
                  {data.last_check ? " · " + t("last check {when}", { when: agoText(data.last_check, i18n) }) : ""}
                </span>
              ) : null}
            </>
          }
        >
          <div className="wl-views" role="group" aria-label={t("View")}>
            {(
              [
                ["list", "list", t("List")],
                ["cards", "layout-grid", t("Cards")],
              ] as const
            ).map(([key, icon, label]) => (
              <button key={key} type="button" className={view === key ? "on" : ""} aria-pressed={view === key} title={label} onClick={() => setView(key)}>
                <Icon name={icon} size={15} />
                <span>{label}</span>
              </button>
            ))}
          </div>
          <button className="btn small" onClick={() => setAdding(true)} title={t("Add a title")}>
            <Icon name="plus" size={15} /> <span className="wl-btn-label">{t("Add")}</span>
          </button>
          <button className="btn small wl-check-top" disabled={!!running || check.isPending} onClick={startCheck} title={checkTitle}>
            <Icon name="search-check" size={15} /> {t("Check now")}
          </button>
        </TopBar>
        <div className="wl-toolbar">
          {many ? (
            <div className="chips wl-who">
              <Chip active={!who} onClick={() => setWho("")}>
                {t("Everyone")}
              </Chip>
              {readers.map((r) => (
                <Chip key={r.id} active={who === r.id} onClick={() => setWho(r.id)}>
                  {r.name}
                </Chip>
              ))}
            </div>
          ) : null}
          <div className="chips wl-status">
            <Chip active={!filter} onClick={() => setFilter("")}>
              {t("All")}
            </Chip>
            {counts.shelf || filter === "shelf" ? (
              <Chip dot="ok" active={filter === "shelf"} onClick={() => setFilter(filter === "shelf" ? "" : "shelf")}>
                {nt("{n} on the shelf", "{n} on the shelf", counts.shelf)}
              </Chip>
            ) : null}
            {counts.magazin || filter === "magazin" ? (
              <Chip dot="brand" active={filter === "magazin"} onClick={() => setFilter(filter === "magazin" ? "" : "magazin")}>
                {nt("{n} in the stacks", "{n} in the stacks", counts.magazin)}
              </Chip>
            ) : null}
            {counts.lent || filter === "lent" ? (
              <Chip dot="ink-faint" active={filter === "lent"} onClick={() => setFilter(filter === "lent" ? "" : "lent")}>
                {nt("{n} lent or elsewhere", "{n} lent or elsewhere", counts.lent)}
              </Chip>
            ) : null}
          </div>
          <label className="wl-sort">
            <span>{t("Sort")}</span>
            <select value={sort} onChange={(e) => setSort(e.target.value as WishSort)}>
              <option value="added">{t("As added")}</option>
              <option value="title">{t("Title")}</option>
              <option value="status">{t("Availability")}</option>
              <option value="checked">{t("Last checked")}</option>
            </select>
          </label>
        </div>
        {data && all.length ? (
          <CheckPanel
            job={running ?? mine}
            oldest={data.oldest_check}
            never={data.never_checked}
            busy={!!running || check.isPending}
            onCheck={startCheck}
            title={checkTitle}
          />
        ) : null}
        {check.error ? <Notice tone="bad">{check.error.message}</Notice> : null}
        {error && !data ? <Notice tone="bad">{error.message}</Notice> : null}
        {isPending && !data ? <div className="skeleton" style={{ height: 240, margin: 16 }} /> : null}
        {data && !shown.length ? (
          <Empty icon="heart" title={all.length ? t("Nothing found.") : t("No wishes here.")}>
            {!all.length ? <p className="muted small">{t("Add a title here, or with the heart in Search.")}</p> : null}
          </Empty>
        ) : null}
        {view === "cards" && shown.length ? (
          <div className="wl-grid">
            {shown.map((w) => (
              <WishCard key={wishKey(w)} wish={w} readerName={many ? readerName(readers, w.reader) : ""} lit={lit(w)} />
            ))}
          </div>
        ) : (
          groups.map(([r, list]) => (
            <section key={r.id} className="wl-group">
              <div className="sec wl-group-head">
                {many ? <span className="wl-avatar">{r.name.slice(0, 1).toUpperCase()}</span> : null}
                <span className="sec-label">{`${r.name} · ${list.length}`}</span>
              </div>
              <ul className="sheet-list wl-rows">
                {list.map((w) => (
                  <WishRow key={wishKey(w)} wish={w} readerName={readerName(readers, w.reader)} lit={lit(w)} />
                ))}
              </ul>
            </section>
          ))
        )}
        <AddSheet open={adding} onClose={() => setAdding(false)} />
      </div>
    </ShortNames.Provider>
  );
}

const job = (j: Job | undefined) => (j && (isActive(j) || recentlyFinished(j)) ? j : undefined);
const wishKey = (w: Wish) => w.reader + "|" + w.item_id;

export function agoText(ts: number, { t, nt }: Pick<I18n, "t" | "nt">): string {
  const mins = Math.max(0, Math.round((Date.now() / 1000 - ts) / 60));
  if (mins < 2) return t("just now");
  if (mins < 60) return nt("{n} minute ago", "{n} minutes ago", mins);
  const hours = Math.round(mins / 60);
  if (hours < 24) return nt("{n} hour ago", "{n} hours ago", hours);
  return nt("{n} day ago", "{n} days ago", Math.round(hours / 24));
}

/** "Check now" and what it did (old page: the sheet above the list). */
function CheckPanel({
  job,
  oldest,
  never,
  busy,
  onCheck,
  title,
}: {
  job: Job | undefined;
  oldest: number | null;
  never: number;
  busy: boolean;
  onCheck: () => void;
  title: string;
}) {
  const i18n = useI18n();
  const { t, nt } = i18n;
  const running = job && isActive(job);
  let icon = "clock";
  let tone = "";
  let line: ReactNode;
  if (running) {
    const r = checkResult(job);
    icon = "loader";
    line = (
      <span>
        <b>{t("Checking {done} of {total}…", { done: job.done, total: job.total })}</b>
        {r.limited === "budget" ? (
          <span className="muted small"> · {t("today's budget covers {n} of {total}", { n: job.total, total: r.wanted })}</span>
        ) : null}
      </span>
    );
  } else if (job) {
    const r = checkResult(job);
    const short = r.limited === "budget" || r.limited === "paused" || !!job.error;
    icon = short ? "triangle-alert" : "circle-check";
    tone = short ? "warn" : "ok";
    const ago = job.finished_at ? agoText(job.finished_at, i18n) : "";
    line = job.error ? (
      <span className="warn">{job.error}</span>
    ) : !r.wanted ? (
      <span>{t("Nothing to check.")}</span>
    ) : (
      <span className="small">
        {r.fresh ? (
          <b className="ok">{nt("{n} newly on the shelf.", "{n} newly on the shelf.", r.fresh)} </b>
        ) : job.done ? (
          t("Nothing new on the shelf.") + " "
        ) : null}
        {r.limited === "budget" ? (
          <span className="warn">{t("Checked {done} of {total}, budget for today used.", { done: job.done, total: r.wanted })}</span>
        ) : r.limited === "paused" ? (
          <span className="warn">
            {t("Checked {done} of {total}, VÖBB requests are paused after errors.", { done: job.done, total: r.wanted })}
          </span>
        ) : r.limited === "batch" ? (
          <span className="muted">{t("Checked {done} of {total}, the rest with the next check.", { done: job.done, total: r.wanted })}</span>
        ) : (
          <span className="muted">{nt("{n} title checked {ago}.", "{n} titles checked {ago}.", job.done, { ago })}</span>
        )}
        {r.errors ? <span className="warn"> {nt("{n} could not be read.", "{n} could not be read.", r.errors)}</span> : null}
      </span>
    );
  } else {
    line = (
      <span className="muted small">
        {oldest ? t("Oldest check: {ago}.", { ago: agoText(oldest, i18n) }) + " " : ""}
        {never
          ? nt(
              "{n} title was never checked - Check now asks VÖBB.",
              "{n} titles were never checked - Check now asks VÖBB.",
              never,
            ) + " "
          : ""}
        {t("Checked once a day by itself.")}
      </span>
    );
  }
  return (
    <section className="wl-check" aria-live="polite">
      <div className="wl-check-line">
        <Icon name={icon} size={16} className={(running ? "spinning " : "") + tone} />
        <div className="grow">{line}</div>
        <button className="btn small wl-check-btn" disabled={busy} onClick={onCheck} title={title}>
          <Icon name="rotate-cw" size={14} /> {t("Check now")}
        </button>
      </div>
      {running ? (
        <div className="bar" role="progressbar" aria-valuemin={0} aria-valuemax={job.total} aria-valuenow={job.done}>
          <span style={{ width: `${Math.round((100 * job.done) / (job.total || 1))}%` }} />
        </div>
      ) : null}
    </section>
  );
}

const STATUS_STAMP: Record<Wish["status"], [string, string]> = {
  shelf: ["ok", "On the shelf"],
  magazin: ["brand", "In the stacks"],
  lent: ["ink", "Lent"],
  nothere: ["ink", "Elsewhere"],
  unchecked: ["ink", "Not checked"],
  pending: ["warn", "Looking it up"],
};

function WishStamp({ wish: w }: { wish: Wish }) {
  const { t } = useI18n();
  const [tone, label] = STATUS_STAMP[w.status];
  return <Stamp tone={tone}>{t(label)}</Stamp>;
}

/** Where it stands: shelf marks and libraries, back date, "only: …", lookup state. */
function WishWhere({ wish: w }: { wish: Wish }) {
  const i18n = useI18n();
  const { t } = i18n;
  const shortBranch = useShortName();
  return (
    <>
      {w.status === "shelf" || w.status === "magazin"
        ? w.places.map((p) => (
            <span key={p.branch + p.mark} className="place" title={p.branch}>
              {p.mark ? <span className="sig">{p.mark}</span> : null} {shortBranch(p.branch)}
              {w.status === "magazin" ? <span className="muted"> · {t("closed stacks")}</span> : null}
            </span>
          ))
        : null}
      {(w.status === "shelf" || w.status === "magazin") && w.more ? <span className="muted">+{w.more}</span> : null}
      {w.status === "lent" && w.back ? <span className="muted">{t("back {date}", { date: i18n.date(w.back) })}</span> : null}
      {w.status === "nothere" && w.branches.length ? (
        <span className="muted">{t("only: {branches}", { branches: w.branches.map(shortBranch).join(", ") })}</span>
      ) : null}
      {w.status === "pending" ? <span className="muted">{w.error || t("looking it up in VÖBB…")}</span> : null}
      {w.error && w.status !== "pending" ? <span className="warn">{w.error}</span> : null}
    </>
  );
}

/** A copy in the stacks: order it to the pickup shelf (the order page confirms first). */
function OrderLink({ wish: w }: { wish: Wish }) {
  const { t } = useI18n();
  const shortBranch = useShortName();
  if (!w.magazin) return null;
  const href = "/app/order?" + new URLSearchParams({ item_id: w.item_id, account: w.reader, next: "/app/wishlist" });
  return (
    <a
      className="btn small soft wl-order"
      href={href}
      title={w.magazin_branch ? t("In the Magazin at {place}", { place: shortBranch(w.magazin_branch) }) : undefined}
    >
      <Icon name="package" size={14} /> <span className="o-long">{t("Order to the pickup shelf")}</span>
      <span className="o-short">{t("Order")}</span>
    </a>
  );
}

/** The wish's format and the work's other VÖBB versions (docs/WEB.md "Wishlist from Discover"). */
function Editions({ wish: w }: { wish: Wish }) {
  const { t, nt } = useI18n();
  const look = useStartJob<{ item_id: string; reader: string }>("/wishlist/editions");
  const lookJob = useJob("editions:" + w.item_id);
  const sw = useSwitchEdition();
  const f = w.format;
  if (!f) return null;
  const others = f.others ?? [];
  const book = others.find((o) => o.print);
  const looking = look.isPending || (lookJob && isActive(lookJob));
  return (
    <div className="wl-ed">
      {!f.print ? (
        <span className="warn wl-media">
          <Icon name={mediaIcon(f.media)} size={13} /> {f.media || t("not a book")}
        </span>
      ) : null}
      {!f.print && book ? (
        <button
          className="wl-pill"
          disabled={sw.isPending}
          onClick={() => sw.mutate({ item_id: w.item_id, reader: w.reader, to: book.item_id })}
        >
          <Icon name={mediaIcon(book.media_type)} size={13} /> {t("Switch to the book")}
        </button>
      ) : !f.print && f.others === null ? (
        <button
          className="wl-pill"
          disabled={!!looking}
          title={t("One catalogue search (about 3 VÖBB requests)")}
          onClick={() => look.mutate({ item_id: w.item_id, reader: w.reader })}
        >
          <Icon name={looking ? "loader" : "search"} size={13} className={looking ? "spinning" : ""} /> {t("Look for the book")}
        </button>
      ) : !f.print ? (
        <span className="muted">{t("No printed edition at VÖBB.")}</span>
      ) : null}
      {others.length ? (
        <details className="wl-more">
          <summary>{nt("+{n} edition", "+{n} editions", others.length)}</summary>
          <div>
            {t("Other editions:")}{" "}
            {others.map((o, i) => (
              <span key={o.item_id}>
                <Link to="/item/$id" params={{ id: o.item_id }} title={o.title}>
                  <Icon name={mediaIcon(o.media_type)} size={13} /> {o.media_type || t("Book")}
                </Link>
                {i < others.length - 1 ? ", " : ""}
              </span>
            ))}
          </div>
        </details>
      ) : null}
      {look.error || sw.error ? <span className="bad">{(look.error ?? sw.error)!.message}</span> : null}
    </div>
  );
}

function ReadNote({ wish: w }: { wish: Wish }) {
  const { t } = useI18n();
  const { readers } = useReader();
  if (!w.read_by.length) return null;
  return (
    <span className="read-note">
      <Icon name="history" size={12} /> {t("read by {who}", { who: w.read_by.map((r) => readerName(readers, r)).join(", ") })}
    </span>
  );
}

function bookHref(w: Wish): string {
  return "/app/book?" + new URLSearchParams({ isbn: w.isbn, title: w.title, author: w.author });
}

function WishTitle({ wish: w, className }: { wish: Wish; className: string }) {
  const title = (
    <>
      <Icon name={mediaIcon(w.media)} size={14} className="wl-mi" />
      <span>{w.title}</span>
      {w.platform ? <span className="platform"> {w.platform}</span> : null}
    </>
  );
  return w.status === "pending" ? (
    <a href={bookHref(w)} className={className}>
      {title}
    </a>
  ) : (
    <Link to="/item/$id" params={{ id: w.item_id }} className={className} viewTransition>
      {title}
    </Link>
  );
}

function WishRow({ wish: w, readerName, lit }: { wish: Wish; readerName: string; lit: boolean }) {
  const i18n = useI18n();
  const { t } = i18n;
  const remove = useRemoveWish();
  const drop = () => remove.mutate({ item_id: w.item_id, reader: w.reader });
  return (
    <li className={"wish st-" + w.status}>
      <SwipeRow left={{ label: t("Remove"), sub: readerName, icon: "trash-2", tone: "line", onCommit: drop }}>
        <div className={"row wl-row" + (lit ? " flash" : "")}>
          <Cover cover={w.cover || null} media={w.media} />
          <div className="wl-main">
            <WishTitle wish={w} className="row-title stretch wl-title" />
            <span className="row-sub">
              {w.series ? <SeriesTag name={w.series} author={w.author} number={w.number} /> : null}
              {w.author || w.platform ? <span className="wl-author">{w.author || w.platform}</span> : null}
              <ReadNote wish={w} />
            </span>
            <Editions wish={w} />
          </div>
          <div className="wl-state">
            <span className="wl-stamp">
              <WishStamp wish={w} />
            </span>
            <span className="wl-where">
              <WishWhere wish={w} />
              <OrderLink wish={w} />
            </span>
            {w.checked_at ? <span className="wl-ago-s">{t("checked {ago}", { ago: agoText(w.checked_at, i18n) })}</span> : null}
          </div>
          <span className="wl-ago" title={t("Last checked")}>
            {w.checked_at ? agoText(w.checked_at, i18n) : "—"}
          </span>
          <button className="icon-btn wl-x" aria-label={t("Remove")} title={t("Remove")} onClick={drop}>
            <Icon name="x" size={16} />
          </button>
        </div>
      </SwipeRow>
    </li>
  );
}

function WishCard({ wish: w, readerName, lit }: { wish: Wish; readerName: string; lit: boolean }) {
  const i18n = useI18n();
  const { t } = i18n;
  const remove = useRemoveWish();
  return (
    <article className={"wcard st-" + w.status + (lit ? " flash" : "")}>
      <div className="wc-cover">
        <Cover cover={w.cover || null} media={w.media} className="wc-img" />
        <span className="wc-tl">
          {w.platform ? <span className="platform">{w.platform}</span> : null}
          <WishStamp wish={w} />
        </span>
        <span className="wc-media">
          <Icon name={mediaIcon(w.media)} size={14} />
        </span>
        {readerName ? <span className="wc-who">{readerName}</span> : null}
      </div>
      <div className="wc-body">
        <WishTitle wish={w} className="wc-title stretch" />
        {w.series ? <SeriesTag name={w.series} author={w.author} number={w.number} /> : null}
        {w.author || w.platform ? <span className="muted wc-author">{w.author || w.platform}</span> : null}
        <ReadNote wish={w} />
        <div className="wc-where">
          <WishWhere wish={w} />
        </div>
        {w.checked_at ? <span className="wc-ago">{t("checked {ago}", { ago: agoText(w.checked_at, i18n) })}</span> : null}
        <Editions wish={w} />
        <div className="wc-foot">
          <OrderLink wish={w} />
          <button
            className="icon-btn wl-x"
            aria-label={t("Remove")}
            title={t("Remove")}
            onClick={() => remove.mutate({ item_id: w.item_id, reader: w.reader })}
          >
            <Icon name="x" size={16} />
          </button>
        </div>
      </div>
    </article>
  );
}

/** Add by title / author / ISBN (looked up in VÖBB in the background), or several at once. */
function AddSheet({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { t, nt } = useI18n();
  const { reader, readers } = useReader();
  const [forWho, setFor] = useState("");
  const who = forWho || reader;
  const [many, setMany] = useState(false);
  const [one, setOne] = useState({ title: "", author: "", isbn: "" });
  const [text, setText] = useState("");
  const add = useAddWish();
  const bulk = useBulkWish();
  const [done, setDone] = useState("");
  const person = readerName(readers, who);
  const picks = text.split("\n").map(parsePick).filter((p) => p !== null);
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    setDone("");
    if (many) {
      bulk.mutate(
        { reader: who, kind: "book", picks },
        {
          onSuccess: (r) => {
            setDone(bulkText(r, person, nt));
            setText("");
          },
        },
      );
    } else {
      add.mutate(
        { reader: who, ...one },
        {
          onSuccess: (r) => {
            setDone(
              r.added
                ? t("'{title}' is on {person}'s wishlist - looking it up in VÖBB.", { title: one.title || one.isbn, person })
                : nt("{n} was already on it.", "{n} were already on it.", r.skipped),
            );
            setOne({ title: "", author: "", isbn: "" });
          },
        },
      );
    }
  };
  const err = add.error ?? bulk.error;
  return (
    <Sheet open={open} onClose={onClose} label={t("Add a title")} title={<h2>{t("Add a title")}</h2>}>
      <form className="wl-add" onSubmit={submit}>
        {readers.length > 1 ? (
          <div className="chips wl-add-for" role="radiogroup" aria-label={t("For")}>
            <span className="chips-label">{t("For")}</span>
            {readers.map((r: Reader) => (
              <Chip key={r.id} active={r.id === who} onClick={() => setFor(r.id)}>
                {r.name}
              </Chip>
            ))}
          </div>
        ) : null}
        <div className="segmented">
          <button type="button" className={!many ? "on" : ""} onClick={() => setMany(false)}>
            {t("One title")}
          </button>
          <button type="button" className={many ? "on" : ""} onClick={() => setMany(true)}>
            {t("Several at once")}
          </button>
        </div>
        {many ? (
          <label className="wl-field">
            <span>{t("One per line: an ISBN, or title; author")}</span>
            <textarea rows={6} value={text} onChange={(e) => setText(e.target.value)} />
          </label>
        ) : (
          <>
            <label className="wl-field">
              <span>{t("Title")}</span>
              <input className="field" value={one.title} onChange={(e) => setOne({ ...one, title: e.target.value })} />
            </label>
            <label className="wl-field">
              <span>{t("Author")}</span>
              <input className="field" value={one.author} onChange={(e) => setOne({ ...one, author: e.target.value })} />
            </label>
            <label className="wl-field">
              <span>{t("ISBN")}</span>
              <input
                className="field"
                inputMode="numeric"
                value={one.isbn}
                onChange={(e) => setOne({ ...one, isbn: e.target.value })}
              />
            </label>
          </>
        )}
        <p className="muted small">{t("The gateway looks each title up in VÖBB in the background and keeps watching it - also when the library does not have it yet.")}</p>
        {done ? <Notice tone="info" icon="circle-check">{done}</Notice> : null}
        {err ? <Notice tone="bad">{err.message}</Notice> : null}
        <div className="sheet-actions">
          <button
            className="btn primary"
            disabled={add.isPending || bulk.isPending || (many ? !picks.length : !(one.title.trim() || one.isbn.trim()))}
          >
            <Icon name="heart" size={15} /> {many ? nt("Add {n} title", "Add {n} titles", picks.length) : t("Add")}
          </button>
        </div>
      </form>
    </Sheet>
  );
}

export function bulkText(r: BulkOut, person: string, nt: I18n["nt"]): string {
  let text = nt("{n} title added to {person}'s wishlist.", "{n} titles added to {person}'s wishlist.", r.added, { person });
  if (r.skipped) text += " " + nt("{n} was already on it.", "{n} were already on it.", r.skipped);
  if (r.capped) text += " " + nt("{n} more left out: at most {max} at once.", "{n} more left out: at most {max} at once.", r.capped, { max: 20 });
  return text;
}

export function shortBranch(branch: string): string {
  return branch.replace(/^[^:]+:\s*/, "");
}

/** The server's short library names ("Wasserturm", "KiJuBi") for the page's data. */
export const ShortNames = createContext<Record<string, string>>({});

export function useShortName(): (branch: string) => string {
  const names = useContext(ShortNames);
  return (branch) => names[branch] ?? shortBranch(branch);
}

/** A series tag: "Woodwalkers 3" → the series page. States (read, next ...) come from the
 * series page; here it is only the link. */
export function SeriesTag({ name, author, number }: { name: string; author?: string; number?: number | null }) {
  return (
    <Link to="/series" search={{ name, author: author || undefined }} className="series-tag">
      <Icon name="list-ordered" size={12} /> {name}
      {number !== null && number !== undefined ? ` ${number}` : ""}
    </Link>
  );
}
