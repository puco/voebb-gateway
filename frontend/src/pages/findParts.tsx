/** Pieces of the find area (Search, item, book, Discover): read stamps and the ✓ Read
 * toggle, where a title is on the shelf, wish buttons, card covers, select mode. */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Calendar } from "lucide-react";
import { useEffect, useState, useSyncExternalStore, type ReactNode } from "react";
import { bulk, refetchFind, wishBook, type Pick, type ReadHit, type Where } from "../api/find";
import { afterReadMark, markManyRead, markRead, setReadDate, unmarkRead } from "../api/reading";
import { useReader } from "../hooks/reader";
import { useI18n } from "../i18n";
import { mediaIcon } from "../ui/Cover";
import { Icon } from "../ui/Icon";
import { Stamp } from "../ui/Page";
import { WishHeart, type WishTarget } from "../ui/WishHeart";
import { allOrNone, branchLabel, whereTone } from "./findLogic";

const DESKTOP = "(min-width: 1024px)";

/** True at the desktop width (the wide layout; phones keep the binding phone design). */
export function useDesktop(): boolean {
  return useSyncExternalStore(
    (fn) => {
      const m = window.matchMedia?.(DESKTOP);
      m?.addEventListener("change", fn);
      return () => m?.removeEventListener("change", fn);
    },
    () => window.matchMedia?.(DESKTOP).matches ?? false,
  );
}

/** Runs ``reset`` (state setters) while rendering when ``value`` changed - React's way to
 * adjust state to a new prop, without an effect. */
export function useOnChange<T>(value: T, reset: () => void): void {
  const [prev, setPrev] = useState(value);
  if (!Object.is(prev, value)) {
    setPrev(value);
    reset();
  }
}

/** A small stable tilt per stamp, like the web app's rubber stamps. */
export function tilt(seed: string): number {
  let h = 0;
  for (const c of seed) h = (h * 31 + c.charCodeAt(0)) | 0;
  return ((Math.abs(h) % 7) - 3) * 0.6;
}

// ------------------------------------------------------------------ read

/** "BEN HAS IT NOW" (warn), "LEA READ IT" (muted); "?" when only title + author match. */
export function ReadStamps({ read, seed = "" }: { read: ReadHit[]; seed?: string }) {
  const { t, date } = useI18n();
  if (!read.length) return null;
  return (
    <>
      {read.map((h) => {
        const guess = !h.exact && h.kind !== "marked";
        const text = h.kind === "now" ? t("{person} has it now", { person: h.name }) : t("{person} read it", { person: h.name });
        const title =
          (h.kind === "borrowed"
            ? t("{person} borrowed it (returned {date})", { person: h.name, date: date(stamp(h.when), { day: "2-digit", month: "2-digit", year: "numeric" }) })
            : text) + (guess ? " · " + t("Matched by title and author - maybe another edition") : "");
        return (
          <span className="fp-read-stamp" title={title} key={h.reader + h.kind}>
            <Stamp tone={h.kind === "now" ? "warn" : "ink"} tilt={tilt(seed + h.reader)}>
              {text + (guess ? "?" : "")}
            </Stamp>
          </span>
        );
      })}
    </>
  );
}

const stamp = (when: number | null | undefined) => (when ? new Date(when * 1000).toISOString() : "");

/** The longer form (item and book pages): one line per person. */
export function ReadNotes({ read }: { read: ReadHit[] }) {
  const { t, date } = useI18n();
  if (!read.length) return null;
  return (
    <div className="fp-read-notes">
      {read.map((h) => (
        <span className={"fp-read-note " + h.kind} key={h.reader + h.kind}>
          <Icon name="history" size={13} />
          {h.kind === "now"
            ? t("{person} has it now", { person: h.name })
            : h.kind === "borrowed"
              ? t("{person} borrowed it (returned {date})", {
                  person: h.name,
                  date: date(stamp(h.when), { day: "2-digit", month: "2-digit", year: "numeric" }),
                })
              : t("{person} read it", { person: h.name })}
          {!h.exact && h.kind !== "marked" ? <span className="muted"> ({t("other edition?")})</span> : null}
        </span>
      ))}
    </div>
  );
}

export type BookRef = { item_id?: string; isbn?: string; title?: string; author?: string };

const readBook = (p: Pick) => ({ item_id: p.id ?? "", isbn: p.isbn ?? "", title: p.title ?? "", author: p.author ?? "" });

/** ✓ Read for the "For" reader: pressed = marked; press again to undo. Local only. */
export function ReadToggle({ book, marked, full = false }: { book: BookRef; marked: string; full?: boolean }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const { reader, readers } = useReader();
  const [shown, setShown] = useState<string | null>(null);
  useOnChange(marked, () => setShown(null));
  const on = shown ?? marked;
  const name = readers.find((r) => r.id === reader)?.name ?? reader;
  const toggle = useMutation({
    // the mark as it was on the click (onMutate re-renders before mutationFn runs)
    mutationFn: async (was: string) => (was ? (await unmarkRead({ reader, key: was }), "") : (await markRead({ reader, ...book })).key),
    onMutate: (was: string) => setShown(was ? "" : "pending"),
    onSuccess: (key) => setShown(key),
    onError: () => setShown(null),
    onSettled: () => afterReadMark(qc),
  });
  return (
    <button
      type="button"
      className={"fp-read-btn" + (on ? " on" : "") + (full ? " full" : "")}
      aria-pressed={!!on}
      title={(on ? t("Marked as read - click to undo") : t("Mark as read")) + " · " + name}
      aria-label={full ? undefined : t("Mark as read")}
      disabled={toggle.isPending}
      onClick={(e) => {
        e.preventDefault();
        e.stopPropagation();
        toggle.mutate(on);
      }}
    >
      <Icon name="check" size={16} />
      {full ? <span>{t("Read")}</span> : null}
    </button>
  );
}

/** When the reader read it (their own mark): "read Mar 2025" or "add the date". */
export function ReadDate({ markKey, readOn }: { markKey: string; readOn: string }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const { reader } = useReader();
  const [open, setOpen] = useState(false);
  const [text, setText] = useState(readOn);
  const save = useMutation({
    mutationFn: () => setReadDate({ reader, key: markKey, read_on: text.trim() }),
    onSuccess: () => {
      setOpen(false);
      afterReadMark(qc);
    },
  });
  if (!markKey) return null;
  return (
    <span className="fp-read-date">
      <button type="button" className="fp-link" onClick={() => setOpen((o) => !o)} title={t("When was it read?")}>
        <Calendar size={13} aria-hidden="true" />
        {readOn ? t("read {date}", { date: readOnText(readOn, t) }) : t("add the date")}
      </button>
      {open ? (
        <form
          className="fp-date-form"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate();
          }}
        >
          <input
            value={text}
            onChange={(e) => setText(e.target.value)}
            size={11}
            maxLength={10}
            inputMode="numeric"
            placeholder={new Date().toISOString().slice(0, 10)}
            aria-label={t("When was it read? YYYY-MM-DD, YYYY-MM or YYYY")}
            title={t("YYYY-MM-DD, YYYY-MM or YYYY - empty removes the date")}
            aria-invalid={save.isError || undefined}
          />
          <button className="btn small" disabled={save.isPending}>
            {t("Save")}
          </button>
          {save.isError ? (
            <span className="bad small" role="alert">
              {save.error.message}
            </span>
          ) : null}
        </form>
      ) : null}
    </span>
  );
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** '2025-03-12' -> '12 Mar 2025', '2025-03' -> 'Mar 2025', '2025' (web.read_on_text). */
export function readOnText(value: string, t: (m: string, v?: Record<string, unknown>) => string): string {
  const [y, m, d] = value.split("-");
  const month = m ? MONTHS[Number(m) - 1] : undefined;
  if (d && month) return t("{day} {month} {year}", { day: Number(d), month: t(month), year: y });
  if (month) return t("{month} {year}", { month: t(month), year: y });
  return y;
}

// ------------------------------------------------------------------ where

/** One line: a dot and where it is on the shelf (desktop: the long text; phones: places). */
export function WhereLine({
  where,
  available,
  availability,
}: {
  where: Where | null | undefined;
  available: boolean | null | undefined;
  availability: string;
}) {
  const { t, lang } = useI18n();
  const tone = whereTone(where, available);
  let long: ReactNode;
  let short: string;
  if (where) {
    const names = (bs: Where["mine"]) => bs.map((b) => branchLabel(b, lang)).join(", ");
    const first = [...where.mine, ...where.other].slice(0, 2);
    const rest = where.mine.length + where.other.length - first.length;
    short = where.any ? names(first) + (rest > 0 ? ` +${rest}` : "") : t("not on the shelf");
    if (!where.any) long = t("Not on the shelf anywhere right now.");
    else if (!where.known || !where.mine.length) {
      long = (
        <>
          {where.known
            ? t("Only at other VÖBB libraries: {branches}", { branches: names(where.other.slice(0, 2)) })
            : t("On the shelf at: {branches}", { branches: names(where.other.slice(0, 2)) })}
          {where.other.length > 2 ? <span className="more"> {t("+ {n} more libraries", { n: where.other.length - 2 })}</span> : null}
        </>
      );
    } else
      long = (
        <>
          {t("On the shelf at your libraries: {branches}", { branches: names(where.mine) })}
          {where.other.length ? <span className="more"> {t("+ {n} more libraries", { n: where.other.length })}</span> : null}
        </>
      );
  } else {
    long = availability || t("see item page");
    short = String(long);
  }
  return (
    <span className={"fp-avail " + tone}>
      <span className={"fp-dot " + tone} />
      <span className="fp-avail-long">{long}</span>
      <span className="fp-avail-short">{short}</span>
    </span>
  );
}

// ------------------------------------------------------------------ wishes

/** ♡ plus, on desktop rows, its label: "Wishlist · Anna" or a WATCHING stamp. */
export function WishButton({ target, wishedBy, label = true }: { target: WishTarget; wishedBy: string[]; label?: boolean }) {
  const { t } = useI18n();
  const { reader, readers } = useReader();
  const on = wishedBy.includes(reader);
  const name = readers.find((r) => r.id === reader)?.name ?? "";
  return (
    <span className={"fp-wish" + (on ? " on" : "")}>
      {label ? (
        on ? (
          <Stamp tone="brand" tilt={tilt(target.item_id)}>
            {t("Watching")}
          </Stamp>
        ) : (
          <span className="fp-wish-lbl">
            {t("Wishlist")}
            {readers.length > 1 ? <span className="for"> · {name}</span> : null}
          </span>
        )
      ) : null}
      <WishHeart target={target} wishedBy={wishedBy} />
    </span>
  );
}

/** ♡ for a book from the metadata (no VÖBB record yet): a placeholder wish, looked up in
 * the background. Once on the list it says so (taking it off is on the Wishlist page). */
export function BookHeart({
  book,
  wishedBy,
  label = false,
}: {
  book: { isbn: string; title: string; author: string };
  wishedBy: string[];
  label?: boolean;
}) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const { reader, readers } = useReader();
  const name = readers.find((r) => r.id === reader)?.name ?? "";
  const add = useMutation({
    mutationFn: () => wishBook({ reader, ...book }),
    onSettled: () => refetchFind(qc, ["wishlist"]),
  });
  const on = wishedBy.includes(reader) || add.isSuccess;
  return (
    <span className={"fp-wish" + (on ? " on" : "")}>
      {label && on ? (
        <Stamp tone="brand" tilt={tilt(book.isbn || book.title)}>
          {t("Watching")}
        </Stamp>
      ) : null}
      <button
        type="button"
        className={"icon-btn heart" + (on ? " on" : "") + (label && !on ? " fp-labelled" : "")}
        aria-pressed={on}
        disabled={on || add.isPending}
        title={(on ? t("On the wishlist") : t("Alert me when VÖBB has it on the shelf")) + " · " + name}
        aria-label={t("Wishlist") + " · " + name}
        onClick={(e) => {
          e.preventDefault();
          e.stopPropagation();
          add.mutate();
        }}
      >
        <Icon name="heart" size={18} />
        {label && !on ? (
          <span className="fp-wish-lbl">
            {t("Wishlist")}
            {readers.length > 1 ? <span className="for"> · {name}</span> : null}
          </span>
        ) : null}
      </button>
    </span>
  );
}

// ------------------------------------------------------------------ covers

/** A card's cover: the image, or the title on a tile when there is none. */
export function CardCover({
  isbn,
  title,
  author,
  media = "",
  platform = "",
  chip,
}: {
  isbn: string;
  title: string;
  author?: string;
  media?: string;
  platform?: string;
  chip?: ReactNode;
}) {
  const [failed, setFailed] = useState(false);
  return (
    <span className="fp-cover">
      <span className="fp-jacket" style={{ ["--jacket" as string]: `${hue(title)}` }}>
        <Icon name={mediaIcon(media)} size={22} />
        <b>{title.slice(0, 70)}</b>
        {author ? <span>{author}</span> : null}
      </span>
      {isbn && !failed ? (
        <img src={`/web/cover/${encodeURIComponent(isbn)}?missing=404`} alt="" loading="lazy" onError={() => setFailed(true)} />
      ) : null}
      {platform ? <span className="fp-platform">{platform}</span> : null}
      {chip}
    </span>
  );
}

function hue(text: string): number {
  let h = 0;
  for (const c of text) h = (h * 33 + c.charCodeAt(0)) % 360;
  return h;
}

// ------------------------------------------------------------------ select mode

/** Select mode: "Select all", "Add to wishlist (n)", "Mark as read (n)". */
export function BulkBar({
  kind,
  keys,
  picked,
  setPicked,
  picks,
  onDone,
  max,
}: {
  kind: "item" | "book";
  keys: string[];
  picked: Set<string>;
  setPicked: (s: Set<string>) => void;
  picks: () => Pick[];
  onDone: (message: string) => void;
  max?: number;
}) {
  const { t, nt } = useI18n();
  const qc = useQueryClient();
  const { reader, readers } = useReader();
  const person = readers.find((r) => r.id === reader)?.name ?? reader;
  const run = useMutation({
    // ✓ Read goes through the read-mark routes like every other ✓; ♡ is a bulk wish
    mutationFn: async (what: "wish" | "read") =>
      what === "read"
        ? { what: "read" as const, ...(await markManyRead({ reader, books: picks().map(readBook) })) }
        : { what: "wish" as const, ...(await bulk({ reader, kind, picks: picks() })) },
    onSuccess: (r) => {
      setPicked(new Set());
      if (r.what === "read") onDone(nt("{n} title marked as read for {person}.", "{n} titles marked as read for {person}.", r.marked, { person }));
      else {
        let m = nt("{n} title added to {person}'s wishlist.", "{n} titles added to {person}'s wishlist.", r.added, { person });
        if (r.skipped) m += " " + nt("{n} was already on it.", "{n} were already on it.", r.skipped);
        if (r.capped)
          m += " " + nt("{n} more left out: at most {max} at once from Discover.", "{n} more left out: at most {max} at once from Discover.", r.capped, { max: max ?? 20 });
        onDone(m);
      }
    },
    onError: (e) => onDone(e.message),
    onSettled: (r) => (r?.what === "read" ? afterReadMark(qc) : refetchFind(qc, ["wishlist"])),
  });
  const n = picked.size;
  const all = keys.length > 0 && keys.every((k) => picked.has(k));
  return (
    <div className="fp-bulk">
      <label className="fp-pick-all">
        <input
          type="checkbox"
          checked={all}
          ref={(el) => {
            if (el) el.indeterminate = n > 0 && !all;
          }}
          onChange={() => setPicked(allOrNone(keys, picked))}
        />
        <span>{t("Select all")}</span>
      </label>
      <button className="btn small primary" disabled={!n || run.isPending} onClick={() => run.mutate("wish")}>
        <Icon name="heart" size={15} />
        <span>{t("Add to wishlist")}</span>
        {n ? <span>({n})</span> : null}
      </button>
      <button className="btn small" disabled={!n || run.isPending} onClick={() => run.mutate("read")}>
        <Icon name="check" size={15} />
        <span>{t("Mark as read")}</span>
        {n ? <span>({n})</span> : null}
      </button>
    </div>
  );
}

export function SelectToggle({ on, onChange }: { on: boolean; onChange: (on: boolean) => void }) {
  const { t } = useI18n();
  return (
    <button type="button" className={"btn small fp-select" + (on ? " on" : "")} aria-pressed={on} onClick={() => onChange(!on)}>
      <Icon name="check" size={15} />
      <span>{on ? t("Done") : t("Select")}</span>
    </button>
  );
}

/** A transient message under the toolbar (bulk results). */
export function useToast(): [string, (m: string) => void] {
  const [msg, setMsg] = useState("");
  useEffect(() => {
    if (!msg) return;
    const id = window.setTimeout(() => setMsg(""), 6000);
    return () => window.clearTimeout(id);
  }, [msg]);
  return [msg, setMsg];
}
