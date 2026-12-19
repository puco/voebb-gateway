/** Reading (docs/READERS.md "Reading"): returned loans waiting for "who read it?", what
 * one reader has read (with the date, removable) and what went back from their cards. */
import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { useState, type FormEvent } from "react";
import { bookHref, readingQuery, useReadingWrites, whoButtons, type Mark, type Pending } from "../api/household";
import { ApiError } from "../api/client";
import { readerName, useReader } from "../hooks/reader";
import { useI18n } from "../i18n";
import { Cover } from "../ui/Cover";
import { Icon } from "../ui/Icon";
import { Chip, Empty, Notice, Stamp, TopBar } from "../ui/Page";
import { ddmm, HIcon } from "./householdParts";
import "../styles/household.css";
import "../styles/reading.css";

export function validateReadingSearch(search: Record<string, unknown>): { reader?: string } {
  return typeof search.reader === "string" && search.reader ? { reader: search.reader } : {};
}

export function ReadingPage() {
  const asked = (useSearch({ strict: false }) as { reader?: string }).reader;
  const i18n = useI18n();
  const { t } = i18n;
  const navigate = useNavigate();
  const { reader: mine, readers } = useReader();
  const shown = asked || mine;
  const { data, error, isPending } = useQuery({ ...readingQuery(shown), enabled: !!shown });
  const writes = useReadingWrites(data?.reader ?? shown);
  const person = data?.reader_name ?? readerName(readers, shown);
  const pick = (id: string) => void navigate({ to: "/reading", search: { reader: id }, replace: true });

  const seg = readers.length > 1 ? (
    <div className="chips rd-readers" role="radiogroup" aria-label={t("Reader")}>
      {readers.map((r) => (
        <Chip key={r.id} active={r.id === (data?.reader ?? shown)} onClick={() => pick(r.id)}>
          {r.name}
        </Chip>
      ))}
    </div>
  ) : null;

  return (
    <div className="hh-page rd-page">
      <TopBar
        title={t("Reading")}
        sub={<span className="hh-wide">{t("What the household has read: marks, answered returns and loans since the gateway started.")}</span>}
      >
        <Link to="/readers" className="btn small">
          <Icon name="users" size={15} /> {t("Household")}
        </Link>
      </TopBar>
      {seg}
      {error && !data ? <Notice tone="bad">{error.message}</Notice> : null}
      {isPending && !data ? <div className="skeleton" style={{ height: 240, margin: 16 }} /> : null}
      {data ? (
        <>
          <div className={"rd-layout" + (data.pending.length ? "" : " one")}>
            {data.pending.length ? (
              <section className="hh-block rd-returned">
                <div className="sec">
                  <Icon name="undo-2" size={14} />
                  <span className="sec-label">
                    {t("Returned - who read it?")} · {data.pending.length}
                  </span>
                  <span className="sec-right">
                    <button className="btn small" onClick={() => writes.skipAll.mutate()}>
                      {t("Dismiss all")}
                    </button>
                  </span>
                </div>
                <p className="muted small rd-intro">
                  {t("Loans that left a card. Pick who read them - it is remembered as read for that person.")}
                </p>
                <ul className="sheet-list">
                  {data.pending.map((p) => (
                    <PendingRow
                      key={p.card + p.key}
                      p={p}
                      fallback={data.reader}
                      onAnswer={(who) => writes.answer.mutate({ card: p.card, key: p.key, reader: who })}
                    />
                  ))}
                </ul>
              </section>
            ) : null}
            <section className="hh-block rd-read">
              <div className="sec">
                <HIcon name="book-check" size={14} />
                <span className="sec-label">
                  {t("{person} has read", { person })} · {data.marks.length}
                </span>
              </div>
              {data.marks.length ? (
                <ul className="sheet-list">
                  {data.marks.map((m) => (
                    <MarkRow
                      key={m.key}
                      m={m}
                      onRemove={() => writes.unmark.mutate(m)}
                      onDate={(read_on) => writes.date.mutateAsync({ key: m.key, read_on })}
                    />
                  ))}
                </ul>
              ) : (
                <Empty icon="book-open" title={t("Nothing marked as read yet. Use ✓ Read in Search or Discover, or answer \"who read it?\" for returned books.")} />
              )}
            </section>
          </div>
          <section className="hh-block rd-borrowed">
            <div className="sec">
              <Icon name="history" size={14} />
              <span className="sec-label">
                {t("Borrowed before")} · {person}
              </span>
            </div>
            <p className="muted small rd-intro">
              {t("from the household's cards since the gateway started; VÖBB's older history is not imported")}
            </p>
            {data.borrowed.length ? (
              <ul className="rd-strip">
                {data.borrowed.map((b) => (
                  <li key={b.card + b.title + b.returned_at}>
                    <a href={bookHref(b)} title={b.title}>
                      <Cover cover={b.cover} media={b.media_type} className="cover rd-strip-cover" />
                      <span className="rd-strip-title">{b.title}</span>
                      <span className="muted rd-strip-when">
                        {data.several_cards ? `${b.card_name} · ` : ""}
                        {t("returned {date}", { date: ddmm(i18n, b.returned_at) })}
                      </span>
                    </a>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="muted pad">{t("Nothing returned from {person}'s cards yet.", { person })}</p>
            )}
          </section>
        </>
      ) : null}
    </div>
  );
}

function PendingRow({ p, fallback, onAnswer }: { p: Pending; fallback: string; onAnswer: (reader: string) => void }) {
  const i18n = useI18n();
  const { t } = i18n;
  const { readers } = useReader();
  const { first, others } = whoButtons(p, readers.map((r) => r.id), fallback);
  return (
    <li className="row rd-row">
      <Cover cover={p.cover} media={p.media_type} />
      <span className="row-text">
        <span className="row-title">{p.title}</span>
        {p.author ? <span className="row-sub">{p.author}</span> : null}
        <span className="row-sub">
          {t("{card}'s card", { card: p.card_name })} · {t("returned {date}", { date: ddmm(i18n, p.returned_at) })}
        </span>
        <span className="rd-who">
          {first.map((id) => (
            <button key={id} className="btn small primary" onClick={() => onAnswer(id)}>
              <Icon name="check" size={14} /> {readerName(readers, id)}
            </button>
          ))}
          {others.length ? (
            <select
              className="rd-select"
              aria-label={t("Someone else")}
              value=""
              onChange={(e) => e.target.value && onAnswer(e.target.value)}
            >
              <option value="">{t("someone else…")}</option>
              {others.map((id) => (
                <option key={id} value={id}>
                  {readerName(readers, id)}
                </option>
              ))}
            </select>
          ) : null}
          <button className="icon-btn ring" title={t("Nobody read it")} aria-label={t("Nobody read it")} onClick={() => onAnswer("")}>
            <Icon name="x" size={15} />
          </button>
        </span>
      </span>
    </li>
  );
}

function MarkRow({ m, onRemove, onDate }: { m: Mark; onRemove: () => void; onDate: (v: string) => Promise<unknown> }) {
  const i18n = useI18n();
  const { t } = i18n;
  const [editing, setEditing] = useState(false);
  const [typed, setTyped] = useState(m.read_on);
  const [err, setErr] = useState("");
  const [saving, setSaving] = useState(false);
  const title = m.title || m.isbn || m.item_id;
  const save = async (e: FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setErr("");
    try {
      await onDate(typed.trim());
      setEditing(false);
    } catch (x) {
      setErr(x instanceof ApiError ? x.message : String(x));
    } finally {
      setSaving(false);
    }
  };
  return (
    <li className="row rd-row">
      <a href={bookHref(m)} tabIndex={-1} aria-hidden="true">
        <Cover cover={m.cover} />
      </a>
      <span className="row-text">
        <a className="row-title rd-title" href={bookHref(m)}>
          {title}
        </a>
        {m.author ? <span className="row-sub">{m.author}</span> : null}
        <span className="row-sub">
          <span className="rd-stamp-s">
            <Stamp tone="brand">{t("Read")}</Stamp>
          </span>
          {ddmm(i18n, m.marked_at)}
          {m.marked_by ? ` · ${m.marked_by}` : ""}
        </span>
        <span className="rd-when">
          <button
            type="button"
            className="rd-when-btn"
            aria-expanded={editing}
            title={t("When was it read?")}
            onClick={() => {
              setTyped(m.read_on);
              setErr("");
              setEditing(!editing);
            }}
          >
            <HIcon name="calendar" size={14} />
            {m.read_on ? <span className="rd-on">{t("read {date}", { date: m.read_on_text })}</span> : <span className="rd-add">{t("add the date")}</span>}
          </button>
          {editing ? (
            <form className="rd-date-form" onSubmit={save}>
              <input
                className="field rd-date"
                value={typed}
                onChange={(e) => setTyped(e.target.value)}
                maxLength={10}
                inputMode="numeric"
                autoComplete="off"
                autoFocus
                placeholder={new Date().toISOString().slice(0, 10)}
                aria-label={t("When was it read? YYYY-MM-DD, YYYY-MM or YYYY")}
                title={t("YYYY-MM-DD, YYYY-MM or YYYY - empty removes the date")}
                aria-invalid={!!err}
              />
              <button className="btn small" disabled={saving}>
                {t("Save")}
              </button>
              {err ? (
                <span className="rd-err" role="alert">
                  {err}
                </span>
              ) : null}
            </form>
          ) : null}
        </span>
      </span>
      <span className="rd-stamp">
        <Stamp tone="brand" tilt={-4}>
          {t("Read")}
        </Stamp>
      </span>
      <button className="btn small rd-remove" title={t("Marked as read - click to undo")} aria-label={t("Remove")} onClick={onRemove}>
        <span className="hh-wide">{t("Remove")}</span>
        <Icon name="x" size={15} />
      </button>
    </li>
  );
}
