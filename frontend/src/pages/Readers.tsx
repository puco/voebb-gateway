/** Household (docs/READERS.md): readers, the cards they borrow with, linked logins, their
 * libraries, wishes and followed authors; add, edit, "This is me", unlink, delete. */
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useRef, useState, type FormEvent } from "react";
import { householdQuery, toggleCard, useHouseholdWrite, type Household, type HouseholdReader } from "../api/household";
import { useReader } from "../hooks/reader";
import { useI18n } from "../i18n";
import { Icon } from "../ui/Icon";
import { Notice, Stamp, TopBar } from "../ui/Page";
import { ReaderPicker } from "../ui/ReaderPicker";
import { Avatar, HIcon } from "./householdParts";
import "../styles/household.css";

export function ReadersPage() {
  const { t, nt } = useI18n();
  const { data, error, isPending } = useQuery(householdQuery);
  const write = useHouseholdWrite();
  const [open, setOpen] = useState("");
  const addInput = useRef<HTMLInputElement>(null);
  const focusAdd = () => {
    addInput.current?.scrollIntoView({ behavior: "smooth", block: "center" });
    addInput.current?.focus({ preventScroll: true });
  };
  return (
    <div className="hh-page rs-page">
      <TopBar
        title={t("Household")}
        count={data?.readers.length}
        sub={
          data ? (
            <span className="hh-wide">
              {nt("{n} reader", "{n} readers", data.readers.length)} · {nt("{n} card", "{n} cards", data.cards.length)} ·{" "}
              {t("everyone can act for everyone")}
            </span>
          ) : null
        }
      >
        <button className="btn small primary" onClick={focusAdd}>
          <HIcon name="user-plus" size={15} /> <span className="hh-wide">{t("Add a reader")}</span>
          <span className="hh-narrow">{t("Add")}</span>
        </button>
      </TopBar>
      <ReaderPicker />
      {write.error ? <Notice tone="bad">{write.error.message}</Notice> : null}
      {error && !data ? <Notice tone="bad">{error.message}</Notice> : null}
      {isPending && !data ? <div className="skeleton" style={{ height: 240, margin: 16 }} /> : null}
      {data ? (
        <>
          <ul className="rs-list">
            {data.readers.map((r) => (
              <ReaderCard
                key={r.id}
                r={r}
                household={data}
                open={open === r.id}
                onToggle={() => setOpen(open === r.id ? "" : r.id)}
                onDone={() => setOpen("")}
              />
            ))}
          </ul>
          <AddReader household={data} inputRef={addInput} />
          <section className="hh-paper rs-about">
            <Icon name="info" size={17} />
            <p>
              {t(
                "Readers are the people whose wishes and reading are tracked. A reader can borrow with one or more cards (the first one sets their libraries and alerts), and can be linked to a login - then the pages start with that person. Everyone can act for everyone.",
              )}
            </p>
          </section>
        </>
      ) : null}
    </div>
  );
}

function followsText(r: HouseholdReader, nt: ReturnType<typeof useI18n>["nt"]): string {
  if (!r.follows.length) return "—";
  return r.follows.length === 1 ? r.follows[0] : nt("{n} author", "{n} authors", r.follows.length);
}

function ReaderCard({
  r,
  household,
  open,
  onToggle,
  onDone,
}: {
  r: HouseholdReader;
  household: Household;
  open: boolean;
  onToggle: () => void;
  onDone: () => void;
}) {
  const { t, nt } = useI18n();
  const cardName = (n: string) => household.cards.find((c) => c.name === n)?.display_name ?? n;
  return (
    <li className={"hh-paper rs-reader" + (open ? " open" : "")}>
      <button className="rs-head" aria-expanded={open} onClick={onToggle}>
        <Avatar name={r.name} tone={r.tone} big />
        <span className="rs-text">
          <span className="rs-name">
            <span>{r.name}</span>
            {r.me ? (
              <Stamp tone="brand">
                <span className="hh-wide">{t("This is me")}</span>
                <span className="hh-narrow">{t("Me")}</span>
              </Stamp>
            ) : null}
          </span>
          <span className="rs-sub hh-wide">
            {r.linked ? (
              <>
                {t("Login: {name}", { name: r.login_name || "✓" })}
                {r.me ? ` (${t("you")})` : ""}
              </>
            ) : (
              t("No login linked")
            )}
          </span>
          <span className="rs-sub hh-narrow">
            {r.cards.length ? nt("{n} card", "{n} cards", r.cards.length) : t("no card")} · {r.branches.join(", ") || "—"}
          </span>
          <span className="rs-sub hh-narrow">
            {nt("{n} wish", "{n} wishes", r.wishes)} · {t("follows {who}", { who: followsText(r, nt) })}
          </span>
        </span>
        <span className="rs-edit hh-wide" title={t("Edit")}>
          <HIcon name="pencil" size={17} />
        </span>
        <Icon name="chevron-right" size={18} className="rs-chev hh-narrow" />
      </button>
      {open ? (
        <EditReader r={r} household={household} onDone={onDone} />
      ) : (
        <>
          <dl className="rs-facts hh-wide">
            <dt>
              <HIcon name="id-card" size={15} />
              {t("Cards")}
            </dt>
            <dd>{r.cards.length ? r.cards.map(cardName).join(", ") : <span className="muted">{t("no card - borrows on others' cards")}</span>}</dd>
            <dt>
              <Icon name="map-pin" size={15} />
              {t("Libraries")}
            </dt>
            <dd>{r.branches.join(" · ") || "—"}</dd>
            <dt>
              <Icon name="heart" size={15} />
              {t("Wishlist")}
            </dt>
            <dd>
              <Link to="/wishlist">{nt("{n} wish", "{n} wishes", r.wishes)}</Link>
            </dd>
            <dt>
              <Icon name="book-marked" size={15} />
              {t("Follows")}
            </dt>
            <dd>{followsText(r, nt)}</dd>
          </dl>
          {!r.cards.length ? (
            <p className="rs-note hh-wide">
              {t("Libraries and alerts come from the first card. {person} has none, so the default card's ({card}) are used.", {
                person: r.name,
                card: household.default_card,
              })}
            </p>
          ) : null}
        </>
      )}
    </li>
  );
}

function CardPicks({ all, picked, onChange }: { all: Household["cards"]; picked: string[]; onChange: (cards: string[]) => void }) {
  const names = all.map((c) => c.name);
  return (
    <div className="rs-picks">
      {all.map((c) => (
        <label key={c.name} className="rs-pick">
          <input type="checkbox" checked={picked.includes(c.name)} onChange={() => onChange(toggleCard(names, picked, c.name))} />
          <span>{c.display_name}</span>
        </label>
      ))}
    </div>
  );
}

function EditReader({ r, household, onDone }: { r: HouseholdReader; household: Household; onDone: () => void }) {
  const { t } = useI18n();
  const write = useHouseholdWrite();
  const { setReader } = useReader();
  const [name, setName] = useState(r.name);
  const [cards, setCards] = useState(r.cards);
  const act = (a: Parameters<typeof write.mutate>[0], after?: () => void) =>
    write.mutate(a, {
      onSuccess: () => {
        after?.();
        onDone();
      },
    });
  const save = (e: FormEvent) => {
    e.preventDefault();
    act({ do: "save", reader: r.id, name, cards });
  };
  return (
    <form className="rs-form" onSubmit={save}>
      <div className="sec-label rs-form-label hh-narrow">{t("Edit {person}", { person: r.name })}</div>
      <label className="rs-field">
        <span>{t("Name")}</span>
        <input className="field" value={name} onChange={(e) => setName(e.target.value)} required maxLength={60} />
      </label>
      <fieldset className="rs-field">
        <legend>{t("Cards")}</legend>
        <CardPicks all={household.cards} picked={cards} onChange={setCards} />
        <small className="muted">{t("The first card sets the libraries and alerts.")}</small>
      </fieldset>
      <div className="rs-field">
        <span>{t("Login")}</span>
        <div className="rs-login">
          {r.linked ? (
            <>
              {r.login_name || "✓"} <span className="muted">({t("linked")})</span>
            </>
          ) : (
            <span className="muted">{t("No login linked")}</span>
          )}
        </div>
      </div>
      {write.error ? <Notice tone="bad">{write.error.message}</Notice> : null}
      <div className="rs-actions">
        <button className="btn primary" disabled={write.isPending}>
          {t("Save")}
        </button>
        {household.can_link && !r.me ? (
          <button type="button" className="btn" title={t("Link this reader to your login")} onClick={() => act({ do: "me", reader: r.id }, () => setReader(r.id))}>
            {t("This is me")}
          </button>
        ) : null}
        {r.linked ? (
          <button type="button" className="btn" onClick={() => act({ do: "unlink", reader: r.id })}>
            {t("Unlink login")}
          </button>
        ) : null}
        {r.deletable ? (
          <button
            type="button"
            className="btn danger"
            title={t("Removes their wishlist and read marks too")}
            onClick={() => {
              if (window.confirm(t("Delete {person}? Their wishlist and read marks go too.", { person: r.name }))) act({ do: "delete", reader: r.id });
            }}
          >
            {t("Delete")}
          </button>
        ) : null}
        <button type="button" className="btn rs-cancel" onClick={onDone}>
          {t("Cancel")}
        </button>
      </div>
    </form>
  );
}

function AddReader({ household, inputRef }: { household: Household; inputRef: React.RefObject<HTMLInputElement | null> }) {
  const { t } = useI18n();
  const write = useHouseholdWrite();
  const [name, setName] = useState("");
  const [cards, setCards] = useState<string[]>([]);
  const add = (e: FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    write.mutate(
      { do: "add", name, cards },
      {
        onSuccess: () => {
          setName("");
          setCards([]);
        },
      },
    );
  };
  return (
    <section className="hh-paper rs-add" id="add-reader">
      <h2>{t("Add a reader")}</h2>
      <form onSubmit={add}>
        <input
          ref={inputRef}
          className="field"
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder={t("Name")}
          aria-label={t("Name")}
          required
          maxLength={60}
        />
        <CardPicks all={household.cards} picked={cards} onChange={setCards} />
        <button className="btn primary" disabled={write.isPending}>
          <Icon name="plus" size={16} /> {t("Add")}
        </button>
      </form>
      {write.error ? <Notice tone="bad">{write.error.message}</Notice> : null}
    </section>
  );
}
