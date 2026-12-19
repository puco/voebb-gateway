/** Libraries: every VÖBB branch nearest first, open now / service desk / special hours,
 * the week, notices and a map; filters Mine (★) and Open now. On wide screens a row
 * selects the library for the week panel and the map instead of unfolding. */
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useState } from "react";
import { filterLibraries, firstSelected, librariesQuery, shortHours, type DayHours, type Libraries, type Library } from "../api/household";
import { useReader } from "../hooks/reader";
import { useI18n } from "../i18n";
import { Icon } from "../ui/Icon";
import { Chip, Empty, Notice, Stamp, TopBar } from "../ui/Page";
import { HIcon } from "./householdParts";
import { LibraryMap } from "./LibraryMap";
import "../styles/household.css";

const VIEW_KEY = "voebb-libraries-view";
const DESK_TIP =
  "Service desk hours. Outside them the library is open for self-service with your library card: no games, Tonies or special items, no card renewals, no fees.";

export function LibrariesPage() {
  const i18n = useI18n();
  const { t, nt } = i18n;
  const { reader } = useReader();
  const { data, error, isPending } = useQuery({ ...librariesQuery(reader), enabled: !!reader });
  const [view, setView] = useState<"list" | "map">(() => (localStorage.getItem(VIEW_KEY) === "map" ? "map" : "list"));
  const [open, setOpen] = useState(false);
  const [mine, setMine] = useState(false);
  const [picked, setPicked] = useState("");
  const all = data?.libraries ?? [];
  const rows = filterLibraries(all, { open, mine });
  const favs = all.filter((r) => r.fav);
  const favOpen = favs.filter((r) => r.open_now).length;
  const selected = rows.find((r) => r.name === picked) ?? firstSelected(rows);
  const switchView = (v: "list" | "map") => {
    localStorage.setItem(VIEW_KEY, v);
    setView(v);
  };
  const now = data ? new Date(data.now) : null;
  return (
    <div className="hh-page lb-page">
      <TopBar
        title={t("Libraries")}
        sub={
          now ? (
            <>
              {i18n.date(data!.now, { weekday: "short" })} {i18n.date(data!.now)}, {i18n.time(now.getTime() / 1000)}
              {favs.length
                ? " · " + nt("{open} of your {n} library open now", "{open} of your {n} libraries open now", favs.length, { open: favOpen })
                : ""}
              {data!.home ? " · " + t("nearest first") : ""}
            </>
          ) : null
        }
      >
        <div className="segmented lb-views" role="tablist" aria-label={t("View")}>
          <button className={view === "list" ? "on" : ""} aria-pressed={view === "list"} onClick={() => switchView("list")}>
            <Icon name="list" size={15} /> {t("List")}
          </button>
          <button className={view === "map" ? "on" : ""} aria-pressed={view === "map"} onClick={() => switchView("map")}>
            <HIcon name="map" size={15} /> {t("Map")}
          </button>
        </div>
      </TopBar>
      <div className="chips" role="toolbar">
        {favs.length ? (
          <Chip active={mine} onClick={() => setMine(!mine)}>
            <HIcon name="star" size={14} /> {t("Mine")}
          </Chip>
        ) : null}
        <Chip active={open} onClick={() => setOpen(!open)}>
          <Icon name="clock" size={14} /> {t("Open now")}
        </Chip>
        <Chip
          active={!open && !mine}
          onClick={() => {
            setOpen(false);
            setMine(false);
          }}
        >
          {t("All")} <span className="muted">{all.length}</span>
        </Chip>
      </div>
      {error && !data ? <Notice tone="bad">{error.message}</Notice> : null}
      {isPending && !data ? <div className="skeleton" style={{ height: 320, margin: 16 }} /> : null}
      {data ? (
        <div className={"lb-layout view-" + view}>
          {view === "list" ? (
            <section className="hh-block lb-list">
              {!rows.length ? (
                <Empty icon="building-2" title={open ? t("No library is open right now.") : t("None of your libraries is listed.")} />
              ) : (
                <ul className="sheet-list">
                  {rows.map((r) => (
                    <LibraryRow
                      key={r.name}
                      r={r}
                      data={data}
                      selected={selected?.name === r.name}
                      onSelect={() => setPicked(r.name)}
                    />
                  ))}
                </ul>
              )}
            </section>
          ) : null}
          <aside className="lb-side">
            <section className="hh-paper flush lb-map">
              <LibraryMap rows={rows} home={data.home} selected={view === "list" ? picked : undefined} onSelect={setPicked} />
              <p className="muted small lb-map-foot">{t("Teal = open now, grey = closed, ★ = your libraries.")}</p>
            </section>
            {view === "list" && selected ? (
              <section className="hh-paper lb-week" aria-live="polite">
                <h2>{t("{library} this week", { library: selected.short })}</h2>
                <LibraryMore r={selected} weekday={data.weekday} />
              </section>
            ) : null}
          </aside>
        </div>
      ) : null}
      {data ? (
        <p className="muted small pad lb-notes">
          {!data.home ? t("Set VOEBB_HOME_ADDRESS or VOEBB_HOME_COORDS to see distances.") + " " : ""}
          {data.directory
            ? t("Opening hours, service desk hours and notices from voebb.de, re-read weekly.")
            : t("Opening hours from OpenStreetMap - public holidays and short-notice closures are not included.")}{" "}
          {t("Bookmobiles and libraries without a public address are not listed.")} {t("Locations: © OpenStreetMap contributors.")}
        </p>
      ) : null}
    </div>
  );
}

function DeskText({ desk, short }: { desk: string | null | undefined; short?: boolean }) {
  const { t } = useI18n();
  if (desk === null || desk === undefined) return null;
  return (
    <span className={"lb-desk" + (desk ? "" : " warn")} title={t(DESK_TIP)}>
      {desk ? t("service {hours}", { hours: short ? shortHours(desk) : desk }) : t("no service desk")}
    </span>
  );
}

function StateText({ r }: { r: Library }) {
  return <b className={r.open_now ? "ok" : r.known ? "lb-shut" : "muted"}>{r.state}</b>;
}

function LibraryRow({ r, data, selected, onSelect }: { r: Library; data: Libraries; selected: boolean; onSelect: () => void }) {
  const { t } = useI18n();
  const [unfolded, setUnfolded] = useState(false);
  const click = () => {
    if (window.matchMedia("(min-width: 1024px)").matches) onSelect();
    else setUnfolded(!unfolded);
  };
  return (
    <li className={"lb-row" + (selected ? " sel" : "") + (unfolded ? " open" : "")}>
      <button className="lb-head" aria-expanded={unfolded} onClick={click}>
        <span className={"dot lb-dot" + (r.open_now ? " on" : "")} />
        <span className="row-text">
          <span className="lb-title">
            <span>{r.short}</span>
            {r.fav ? (
              <span className="lb-fav" title={t("your libraries")}>
                <HIcon name="star" size={15} />
              </span>
            ) : null}
            <span className="lb-stamps">
              {r.self_service ? <Stamp tone="brand">{t("Self-service now")}</Stamp> : null}
              {r.special_from ? (
                <Stamp tone="warn">{t("Special hours from {date}", { date: ddmmIso(r.special_from) })}</Stamp>
              ) : null}
              {r.no_return_box ? <Stamp tone="bad">{t("No outside return box")}</Stamp> : null}
            </span>
          </span>
          <span className="row-sub">
            <span className="lb-addr">{r.address || r.name}</span>
            <span className="lb-state-phone">
              <StateText r={r} />
              {r.known && !r.closed_today ? (
                <>
                  {r.today_desk !== null && r.today_desk !== undefined ? " · " : ""}
                  <DeskText desk={r.today_desk} />
                </>
              ) : null}
            </span>
          </span>
        </span>
        <span className="lb-state">
          <StateText r={r} />
          {r.known && !r.closed_today ? (
            <small>{r.today_desk !== null && r.today_desk !== undefined ? <DeskText desk={r.today_desk} /> : r.today}</small>
          ) : r.known ? (
            <small>{t("closed today")}</small>
          ) : null}
        </span>
        <span className="lb-km">{r.distance}</span>
      </button>
      {unfolded ? (
        <div className="lb-more">
          <LibraryMore r={r} weekday={data.weekday} />
        </div>
      ) : null}
    </li>
  );
}

const ddmmIso = (iso: string) => {
  const [, m, d] = iso.split("-");
  return `${d}.${m}.`;
};

function WeekTiles({ days, markToday = true }: { days: DayHours[]; markToday?: boolean }) {
  const { t } = useI18n();
  return (
    <ol className="lb-tiles">
      {days.map((d) => (
        <li key={d.day} className={(markToday && d.today ? "today" : "") + (d.hours ? "" : " shut")}>
          <small>{d.day}</small>
          <b>{shortHours(d.hours) || t("closed")}</b>
          <DeskText desk={d.desk} short />
        </li>
      ))}
    </ol>
  );
}

function LibraryMore({ r }: { r: Library; weekday: number }) {
  const { t } = useI18n();
  const osm = `https://www.openstreetmap.org/?mlat=${r.lat}&mlon=${r.lon}#map=17/${r.lat}/${r.lon}`;
  return (
    <>
      {r.known ? (
        <>
          <WeekTiles days={r.week} />
          {r.upcoming.map((u) => (
            <div key={u.starts}>
              <p className="small">
                <b>
                  {u.regular
                    ? t("From {date}: regular hours again", { date: ddmmIso(u.starts) })
                    : t("From {date}: special hours", { date: ddmmIso(u.starts) })}
                </b>
              </p>
              {!u.regular && u.week.length ? <WeekTiles days={u.week} markToday={false} /> : null}
            </div>
          ))}
        </>
      ) : r.hours_text ? (
        <p className="small">{r.hours_text}</p>
      ) : null}
      {r.notice ? (
        <Notice icon="info" tone="warn">
          {r.notice}
        </Notice>
      ) : null}
      <ul className="lb-facts">
        {r.closed_on_holidays ? <li>{t("Closed on public holidays.")}</li> : null}
        {r.return_box ? (
          <li>
            <Icon name="undo-2" size={14} /> {r.no_return_box ? t("No outside return box") : r.return_box}
          </li>
        ) : null}
        {r.phone ? (
          <li>
            <HIcon name="phone" size={14} /> <a href={"tel:" + r.phone.replace(/[ /]/g, "")}>{r.phone}</a>
          </li>
        ) : null}
        {r.features.length ? (
          <li>
            {r.features.map((f) => (
              <span key={f.name} className="lb-feat" title={f.name}>
                {f.mark}
              </span>
            ))}
          </li>
        ) : null}
        <li>
          <a href={osm} target="_blank" rel="noopener">
            <HIcon name="map" size={14} /> {r.address || t("map")}
          </a>
        </li>
        <li>
          <Link to="/visit" search={{ branch: r.name }}>
            <Icon name="map-pin" size={14} /> {t("Plan a visit")}
          </Link>
        </li>
      </ul>
      {r.hours_checked ? (
        <p className="muted small">
          {r.hours_source === "voebb.de"
            ? t("Checked on voebb.de: {date}", { date: r.hours_checked })
            : t("Checked on OpenStreetMap: {date}", { date: r.hours_checked })}
        </p>
      ) : null}
    </>
  );
}
