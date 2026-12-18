import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useState } from "react";
import { post } from "../api/client";
import { wishlistQuery } from "../api/queries";
import type { Job, Wish } from "../api/types";
import { readerName, useReader } from "../hooks/reader";
import { useI18n } from "../i18n";
import { jobsKey, useJobs } from "../jobs/JobsProvider";
import { isActive, upsertJob } from "../jobs/model";
import { Cover } from "../ui/Cover";
import { Icon } from "../ui/Icon";
import { Chip, Empty, Notice, Section, Stamp, TopBar } from "../ui/Page";
import { SwipeRow } from "../ui/SwipeRow";

type Filter = "" | "shelf" | "magazin" | "lent";
const FILTERS: Record<Exclude<Filter, "">, string[]> = { shelf: ["shelf"], magazin: ["magazin"], lent: ["lent", "nothere"] };

export function WishlistPage() {
  const i18n = useI18n();
  const { t, nt } = i18n;
  const qc = useQueryClient();
  const { data, isPending, error } = useQuery(wishlistQuery);
  const { readers } = useReader();
  const { jobs } = useJobs();
  const [who, setWho] = useState("");
  const [filter, setFilter] = useState<Filter>("");
  const check = useMutation<Job, Error, void>({
    mutationFn: () => post<Job>("/wishlist/check", { reader: who }),
    onSuccess: (job) => qc.setQueryData<Job[]>(jobsKey, (list) => upsertJob(list, job)),
  });
  const running = jobs.find((j) => j.kind === "check_wishes" && j.key.startsWith("wishlist:") && isActive(j));
  const mine = (data?.rows ?? []).filter((r) => !who || r.reader === who);
  const shown = mine.filter((r) => !filter || FILTERS[filter].includes(r.status));
  const count = (f: Exclude<Filter, "">) => mine.filter((r) => FILTERS[f].includes(r.status)).length;
  const groups = readers
    .filter((r) => !who || r.id === who)
    .map((r) => [r, shown.filter((w) => w.reader === r.id)] as const)
    .filter(([, rows]) => rows.length);
  return (
    <>
      <TopBar
        title={t("Wishlist")}
        count={data ? mine.length : undefined}
        sub={
          <span className="fresh">
            {running
              ? t("checking ... {done} of {total}", { done: running.done, total: running.total })
              : data?.oldest_check
                ? t("oldest check {ago}", { ago: agoText(data.oldest_check, i18n) })
                : ""}
          </span>
        }
      >
        <button className="btn small" disabled={!!running || check.isPending} onClick={() => check.mutate()}>
          <Icon name="search-check" size={15} /> {t("Check now")}
        </button>
      </TopBar>
      <div className="chips">
        <Chip active={!who} onClick={() => setWho("")}>
          {t("Everyone")}
        </Chip>
        {readers.map((r) => (
          <Chip key={r.id} active={who === r.id} onClick={() => setWho(r.id)}>
            {r.name}
          </Chip>
        ))}
      </div>
      <div className="chips">
        <Chip active={!filter} onClick={() => setFilter("")}>
          {t("All")}
        </Chip>
        <Chip dot="ok" active={filter === "shelf"} onClick={() => setFilter("shelf")}>
          {nt("{n} on the shelf", "{n} on the shelf", count("shelf"))}
        </Chip>
        <Chip dot="brand" active={filter === "magazin"} onClick={() => setFilter("magazin")}>
          {nt("{n} in the stacks", "{n} in the stacks", count("magazin"))}
        </Chip>
        <Chip dot="ink-faint" active={filter === "lent"} onClick={() => setFilter("lent")}>
          {nt("{n} lent or elsewhere", "{n} lent or elsewhere", count("lent"))}
        </Chip>
      </div>
      {data?.never_checked ? (
        <p className="muted small pad">{nt("{n} wish was never checked.", "{n} wishes were never checked.", data.never_checked)}</p>
      ) : null}
      {error && !data ? <Notice tone="bad">{error.message}</Notice> : null}
      {isPending && !data ? <div className="skeleton" style={{ height: 240, margin: 16 }} /> : null}
      {data && !shown.length ? <Empty icon="heart" title={t("No wishes here.")} /> : null}
      {groups.map(([r, rows]) => (
        <section key={r.id}>
          <Section title={`${r.name} · ${rows.length}`} />
          <ul className="sheet-list">
            {rows.map((w) => (
              <WishRow key={w.reader + w.item_id} wish={w} readerName={readerName(readers, w.reader)} />
            ))}
          </ul>
        </section>
      ))}
    </>
  );
}

export function agoText(ts: number, { t, nt }: ReturnType<typeof useI18n>): string {
  const mins = Math.max(0, Math.round((Date.now() / 1000 - ts) / 60));
  if (mins < 2) return t("just now");
  if (mins < 60) return nt("{n} minute ago", "{n} minutes ago", mins);
  const hours = Math.round(mins / 60);
  if (hours < 24) return nt("{n} hour ago", "{n} hours ago", hours);
  return nt("{n} day ago", "{n} days ago", Math.round(hours / 24));
}

const STATUS_STAMP: Record<Wish["status"], [string, string]> = {
  shelf: ["ok", "On the shelf"],
  magazin: ["brand", "In the stacks"],
  lent: ["ink", "Lent"],
  nothere: ["ink", "Elsewhere"],
  unchecked: ["ink", "Not checked"],
  pending: ["warn", "Looking it up"],
};

function WishRow({ wish: w, readerName }: { wish: Wish; readerName: string }) {
  const i18n = useI18n();
  const { t } = i18n;
  const qc = useQueryClient();
  const remove = useMutation({
    mutationFn: () => post("/wishlist/remove", { item_id: w.item_id, reader: w.reader }),
    onMutate: async () => {
      await qc.cancelQueries({ queryKey: ["wishlist"] });
      const before = qc.getQueryData(wishlistQuery.queryKey);
      qc.setQueryData(wishlistQuery.queryKey, (old) =>
        old ? { ...old, rows: old.rows.filter((r) => !(r.item_id === w.item_id && r.reader === w.reader)) } : old,
      );
      return before;
    },
    onError: (_e, _v, before) => qc.setQueryData(wishlistQuery.queryKey, before),
    onSettled: () => void qc.invalidateQueries({ queryKey: ["wishlist"] }),
  });
  const [tone, label] = STATUS_STAMP[w.status];
  const title = (
    <>
      {w.title}
      {w.platform ? <span className="platform"> {w.platform}</span> : null}
    </>
  );
  const body = (
    <>
      <Cover cover={w.cover || null} media={w.media} />
      <span className="row-text">
        {w.status === "pending" ? (
          <span className="row-title">{title}</span>
        ) : (
          <Link to="/item/$id" params={{ id: w.item_id }} className="row-title stretch" viewTransition>
            {title}
          </Link>
        )}
        <span className="row-sub">
          {w.series ? (
            <SeriesTag name={w.series} author={w.author} number={w.number} />
          ) : w.author ? (
            <span>{w.author}</span>
          ) : null}
          <Stamp tone={tone}>{t(label)}</Stamp>
          {w.places.map((p) => (
            <span key={p.branch + p.mark} className="place">
              {p.mark ? <span className="sig">{p.mark}</span> : null} {shortBranch(p.branch)}
            </span>
          ))}
          {w.more ? <span className="muted">+{w.more}</span> : null}
          {w.back ? <span className="muted">{t("back {date}", { date: i18n.date(w.back) })}</span> : null}
        </span>
      </span>
    </>
  );
  return (
    <li>
      <SwipeRow
        left={{
          label: t("Remove"),
          sub: readerName,
          icon: "trash-2",
          tone: "line",
          onCommit: () => remove.mutate(),
        }}
      >
        <div className="row">
          <div className="row-main">{body}</div>
          <button className="icon-btn" aria-label={t("Remove")} onClick={() => remove.mutate()}>
            <Icon name="x" size={16} />
          </button>
        </div>
      </SwipeRow>
    </li>
  );
}

export function shortBranch(branch: string): string {
  return branch.replace(/^[^:]+:\s*/, "");
}

/** A series tag: "Woodwalkers 3" → the series page. States (read, next ...) come from the
 * series page; here it is only the link. */
export function SeriesTag({ name, author, number }: { name: string; author?: string; number?: number | null }) {
  return (
    <Link
      to="/series"
      search={{ name, author: author || undefined }}
      className="series-tag"
    >
      <Icon name="list-ordered" size={12} /> {name}
      {number !== null && number !== undefined ? ` ${number}` : ""}
    </Link>
  );
}
