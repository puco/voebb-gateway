import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "@tanstack/react-router";
import { useState } from "react";
import { findItemQuery, type FindCopy, type FindItem } from "../api/find";
import { useReader } from "../hooks/reader";
import { useCards, useSession } from "../hooks/session";
import { useI18n } from "../i18n";
import { Cover, mediaIcon } from "../ui/Cover";
import { Icon } from "../ui/Icon";
import { Notice, Section, Stamp, TopBar } from "../ui/Page";
import { ReaderPicker } from "../ui/ReaderPicker";
import { SeriesTag } from "../ui/SeriesTag";
import { branchLabel, copiesShown, kmText, whereTone } from "./findLogic";
import { ReadDate, ReadNotes, ReadStamps, ReadToggle, WishButton } from "./findParts";
import { LibraryMap, type MapPin } from "./LibraryMap";
import "../styles/find.css";
import "../styles/household.css";

const KIND_TONE: Record<string, string> = { ok: "ok", magazin: "brand", lent: "warn", off: "ink" };

const orderUrl = (item: string, card: string, branch: string) =>
  "/app/order?" + new URLSearchParams({ item_id: item, account: card, branch, next: window.location.pathname }).toString();

export function ItemPage() {
  const { id } = useParams({ strict: false }) as { id: string };
  const { t } = useI18n();
  const { reader } = useReader();
  const [card, setCard] = useState("");
  const { data, error, isPending } = useQuery(findItemQuery(id, reader, card));
  return (
    <div className="fp fp-item">
      <TopBar title={t("Title")} back>
        {data ? (
          <WishButton
            target={{ item_id: data.item_id, title: data.full_title, author: data.author, series: data.series, number: data.number }}
            wishedBy={data.wished_by}
            label={false}
          />
        ) : null}
        {data?.url ? (
          <a className="icon-btn" href={data.url} target="_blank" rel="noreferrer" aria-label={t("open in VÖBB")}>
            <Icon name="external-link" size={18} />
          </a>
        ) : null}
      </TopBar>
      <div className="fp-detail">
        <div className="fp-detail-cover">
          {data?.isbn ? (
            <a href={`/web/cover/${encodeURIComponent(data.isbn)}`} target="_blank" rel="noreferrer" tabIndex={-1}>
              <Cover cover={data.isbn} media={data.media_type} className="cover hero" vt={id} />
            </a>
          ) : (
            <Cover cover={null} media={data?.media_type} className="cover hero" vt={id} />
          )}
          {data?.platform ? <span className="fp-platform">{data.platform}</span> : null}
          {data ? (
            <div className="fp-detail-stamps">
              <ReadStamps read={data.read} seed={data.item_id} />
            </div>
          ) : null}
        </div>
        <div className="fp-detail-main">
          <h1 className="fp-h1">
            {data ? <Icon name={mediaIcon(data.media_type)} size={20} className="fp-media-ico" /> : null}
            <span>{data?.title ?? (isPending ? "…" : id)}</span>
          </h1>
          <p className="muted fp-detail-meta">
            {[data?.author, data?.year, data?.isbn ? `ISBN ${data.isbn}` : ""].filter(Boolean).join(" · ")}
          </p>
          {data ? <ItemChips item={data} /> : null}
        </div>
        <div className="fp-detail-body">{data ? <Availability item={data} card={card || data.card} /> : null}</div>
      </div>
      {error && !data ? <Notice tone="bad">{error.message}</Notice> : null}
      {data ? <Copies item={data} /> : null}
      {data ? <Ways item={data} setCard={setCard} /> : null}
    </div>
  );
}

function ItemChips({ item }: { item: FindItem }) {
  const { t } = useI18n();
  return (
    <div className="fp-detail-chips">
      {item.media_type ? (
        <span className="chip">
          <Icon name={mediaIcon(item.media_type)} size={14} />
          {item.media_type}
        </span>
      ) : null}
      {item.series ? <SeriesTag name={item.series} author={item.first_author} number={item.number} /> : null}
      {!item.series && item.series_record ? (
        <Link className="series-tag" to="/series" search={{ name: item.series_name, author: item.first_author || undefined }}>
          <Icon name="library-big" size={12} /> {t("All volumes")}
        </Link>
      ) : null}
      {item.isbn ? (
        <Link className="series-tag" to="/book" search={{ isbn: item.isbn, title: item.full_title, author: item.first_author || undefined }}>
          <Icon name="library-big" size={12} /> {t("All editions")}
        </Link>
      ) : null}
    </div>
  );
}

/** Where it is, the actions (wish, order, plan a visit, VÖBB, read) and who had it. */
function Availability({ item, card }: { item: FindItem; card: string }) {
  const { t, lang } = useI18n();
  const w = item.where;
  const tone = whereTone(w, null);
  const names = (bs: FindItem["where"]["mine"]) => bs.map((b) => branchLabel(b, lang)).join(", ");
  return (
    <section className="fp-avail-card">
      <p className={"fp-avail-big " + tone}>
        <span className={"fp-dot " + tone} />
        <span>
          {!w.any
            ? t("Not on the shelf anywhere right now.")
            : !w.known
              ? t("On the shelf at: {branches}", { branches: names(w.other) })
              : w.mine.length
                ? t("On the shelf at your libraries: {branches}", { branches: names(w.mine) })
                : t("Only at other VÖBB libraries: {branches}", { branches: names(w.other) })}
        </span>
      </p>
      {w.mine.length && w.other.length ? (
        <p className="muted small">
          {t("Also at: {branches}", { branches: names(w.other.slice(0, 4)) })}
          {w.other.length > 4 ? " " + t("+ {n} more libraries", { n: w.other.length - 4 }) : ""}
        </p>
      ) : null}
      <div className="fp-avail-acts">
        <WishButton
          target={{ item_id: item.item_id, title: item.full_title, author: item.author, series: item.series, number: item.number }}
          wishedBy={item.wished_by}
        />
        {item.magazin ? (
          <a className="btn soft" href={orderUrl(item.item_id, card, item.magazin)}>
            <Icon name="package" size={16} />
            <span>{t("Order from the Magazin")}</span>
          </a>
        ) : null}
        {item.visit_branch ? (
          <Link className="btn" to="/visit" search={{ branch: item.visit_branch, tab: "find" }}>
            <Icon name="map-pin" size={16} />
            <span>{t("Plan a visit")}</span>
          </Link>
        ) : null}
        {item.url ? (
          <a className="btn fp-desk-only" href={item.url} target="_blank" rel="noreferrer">
            <Icon name="external-link" size={16} />
            <span>{t("open in VÖBB")}</span>
          </a>
        ) : null}
        {!item.game ? (
          <ReadToggle book={{ item_id: item.item_id, isbn: item.isbn, title: item.full_title, author: item.author }} marked={item.marked} full />
        ) : null}
      </div>
      <p className="muted small fp-avail-note">
        {t("Preferred branches: {branches}", {
          branches: item.preferred.map((b) => b.replace(/^[^:]+:\s*/, "")).join(", ") || t("none set"),
        })}{" "}
        · {item.as_of_text}
      </p>
      <ReaderPicker />
      <ReadNotes read={item.read} />
      {item.marked ? <ReadDate markKey={item.marked} readOn={item.marked_on} /> : null}
    </section>
  );
}

/** Copies: the reader's libraries, or all by distance (desktop: a table like the web app). */
function Copies({ item }: { item: FindItem }) {
  const { t, nt, lang } = useI18n();
  const [all, setAll] = useState(false);
  const shown = copiesShown(item.copies, all, item.preferred);
  const showAll = all || !item.preferred.length;
  const orderHref = (c: FindCopy) => orderUrl(item.item_id, item.card, c.branch);
  return (
    <section className="fp-copies">
      <Section
        title={
          <>
            {t("Copies")}
            {!showAll ? ` · ${t("your libraries")}` : ""}
          </>
        }
        right={
          <span className="fp-copies-right">
            <span className="muted">
              {nt("{n} library", "{n} libraries", item.libraries)} · {nt("{n} copy", "{n} copies", item.copies.length)}
            </span>
            {item.preferred.length ? (
              <span className="fp-seg small" role="group" aria-label={t("Copies")}>
                <button type="button" className={!all ? "on" : ""} aria-pressed={!all} onClick={() => setAll(false)}>
                  {t("Your libraries")}
                </button>
                <button type="button" className={all ? "on" : ""} aria-pressed={all} onClick={() => setAll(true)}>
                  {t("All by distance")}
                </button>
              </span>
            ) : null}
          </span>
        }
      />
      <div className="fp-copy-table" role="table">
        <div className="fp-copy-row th" role="row">
          <span role="columnheader">{t("Branch")}</span>
          <span role="columnheader">{t("Section / location")}</span>
          <span role="columnheader">{t("Shelf mark")}</span>
          <span role="columnheader">{t("Status")}</span>
          <span />
        </div>
        {shown.map((c, n) => (
          <div className={"fp-copy-row kind-" + c.kind} role="row" key={c.branch + c.shelf_mark + n}>
            <span className="br" role="cell">
              <b>{c.mine ? `★ ${c.short}` : c.short}</b>
              {!c.mine && c.km !== null && c.km !== undefined ? <span className="muted"> · {kmText(c.km, lang)}</span> : null}
              {c.hours ? <small className="muted">{c.hours}</small> : null}
            </span>
            <span className="loc muted" role="cell">
              {c.location}
            </span>
            <span className="mark" role="cell">
              {c.shelf_mark ? <span className="sig">{c.shelf_mark}</span> : null}
            </span>
            <span className="st" role="cell">
              <Stamp tone={KIND_TONE[c.kind]} tilt={0}>
                {c.text}
              </Stamp>
              {c.order_info ? <small className="muted">{c.order_info}</small> : null}
            </span>
            <span className="act" role="cell">
              {c.kind === "magazin" ? (
                <a className="btn small soft" href={orderHref(c)}>
                  <Icon name="package" size={14} />
                  {t("Order")}
                </a>
              ) : null}
            </span>
          </div>
        ))}
        {!shown.length ? (
          <p className="muted pad">
            {!item.copies.length ? t("No physical copies listed.") : t("No copy at your libraries.")}{" "}
            {item.copies.length && !all ? (
              <button type="button" className="fp-link" onClick={() => setAll(true)}>
                {t("All by distance")}
              </button>
            ) : null}
          </p>
        ) : null}
      </div>
    </section>
  );
}

const KIND_LABEL: Record<string, string> = {
  walk_in: "walk in",
  hold: "hold",
  order_to_branch: "order to branch",
  reserve: "reserve",
  home_delivery: "home delivery",
};

type ItemPlace = FindItem["places"][number];

/** Ways to get it (the pickup planner) for a card, with VÖBB's fees; per library its
 * distance, today's hours and - for games, Tonies and the like - the service desk, and a
 * map of those libraries. Open by default when none of the reader's libraries has it. */
function Ways({ item, setCard }: { item: FindItem; setCard: (c: string) => void }) {
  const { t, nt } = useI18n();
  const cards = useCards();
  const session = useSession();
  const [open, setOpen] = useState(() => item.where.any && !item.where.mine.length);
  const [picked, setPicked] = useState("");
  const byName = new Map(item.places.map((p) => [p.name, p]));
  const pins: MapPin[] = item.places
    .filter((p) => p.lat !== null && p.lat !== undefined && p.lon !== null && p.lon !== undefined)
    .map((p) => ({
      name: p.name,
      short: p.short,
      lat: p.lat as number,
      lon: p.lon as number,
      fav: p.fav,
      open_now: p.usable_now,
      status: p.open_state || t("hours unknown"),
      today: [p.today, p.desk].filter(Boolean).join(" · "),
      distance: p.distance,
      address: p.address,
      lines: item.needs_service && p.service ? [p.service] : [],
    }));
  return (
    <section className="fp-ways">
      <details open={open} onToggle={(e) => setOpen(e.currentTarget.open)}>
        <summary>
          <span className="fp-sec-label">{t("Ways to get it")}</span>{" "}
          <span className="muted">
            {nt("{n} option", "{n} options", item.options.length)}
            {item.places.length ? " · " + nt("{n} library", "{n} libraries", item.places.length) : ""}
          </span>
        </summary>
        <div className="fp-ways-for">
          <label className="muted">
            {t("for")}{" "}
            <select value={item.card} onChange={(e) => setCard(e.target.value)}>
              {(session?.cards ?? []).map((c) => (
                <option key={c.name} value={c.name}>
                  {cards[c.name]?.display_name || c.name}
                </option>
              ))}
            </select>
          </label>
          <a href="/app/libraries" className="small">
            {t("All libraries by distance")}
          </a>
        </div>
        {item.needs_service ? (
          <p className="fp-ways-desk small">
            <Icon name="info" size={14} />{" "}
            {t("Games, Tonies and other special items are lent only at the service desk, not at the self-service machines.")}
          </p>
        ) : null}
        <ol className="fp-ways-list">
          {item.options.map((o, n) => {
            const place = byName.get(o.pickup_branch);
            return (
              <li key={o.kind + o.pickup_branch + n}>
                <b>{t(KIND_LABEL[o.kind] ?? o.kind)}</b> ·{" "}
                {place?.lat != null && open ? (
                  <button type="button" className="fp-link" onClick={() => setPicked(place.name)} title={t("Show on the map")}>
                    {place.fav ? "★ " : ""}
                    {place.short}
                  </button>
                ) : o.pickup_branch ? (
                  (place?.fav ? "★ " : "") + (place?.short ?? o.pickup_branch.replace(/^[^:]+:\s*/, ""))
                ) : (
                  t("home")
                )}
                {place?.distance ? <span className="muted"> · {place.distance}</span> : null} ·{" "}
                {o.fee === 0 ? t("free") : `${o.fee.toFixed(2).replace(".", ",")} €`} · {o.expected}
                {o.needs_order ? (
                  <>
                    {" "}
                    <a className="fp-link" href={orderUrl(item.item_id, item.card, o.pickup_branch)}>
                      {t("Order")}
                    </a>
                  </>
                ) : null}
                {place ? <PlaceHours place={place} desk={item.needs_service} /> : null}
                {o.note ? <div className="muted small">{o.note}</div> : null}
              </li>
            );
          })}
          {!item.options.length ? <li className="muted">{t("No lendable copy known.")}</li> : null}
        </ol>
        {open && pins.length ? (
          <div className="fp-ways-map">
            <LibraryMap rows={pins} home={item.home} selected={picked} onSelect={setPicked} className="fp-map" />
            <p className="muted small">
              {item.needs_service
                ? t("Teal = service desk staffed now, grey = not now, ★ = your libraries.")
                : t("Teal = open now, grey = closed, ★ = your libraries.")}
            </p>
          </div>
        ) : null}
        <p className="muted small">{t("VÖBB charges order fees even if the item is never collected.")}</p>
      </details>
    </section>
  );
}

/** "Service until 18:00 · today 08:00–22:00 · service 13:00–18:00": the service desk
 * first when the title needs it, else the opening state. */
function PlaceHours({ place, desk }: { place: ItemPlace; desk: boolean }) {
  const { t } = useI18n();
  if (!place.known) return <div className="fp-way-hours muted small">{t("hours unknown")}</div>;
  const lead = desk && place.service ? place.service : place.open_state;
  const today = place.today ? t("today {hours}", { hours: place.today }) : t("closed today");
  return (
    <div className="fp-way-hours small">
      <span className={place.usable_now ? "ok" : "muted"}>{lead}</span>
      <span className="muted">
        {" "}
        · {today}
        {place.desk ? ` · ${place.desk}` : ""}
      </span>
      {desk && place.open_now && !place.service_now ? (
        <div className="warn">{t("Open now, but nobody at the desk: you cannot borrow it until the service desk opens.")}</div>
      ) : null}
    </div>
  );
}
