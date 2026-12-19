import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { ChevronDown } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { findItemQuery, findSearchQuery, type FindHit, type FindSearch } from "../api/find";
import { useReader } from "../hooks/reader";
import { useI18n } from "../i18n";
import { Cover, mediaIcon } from "../ui/Cover";
import { Icon } from "../ui/Icon";
import { Chip, Empty, Notice, Stamp, TopBar } from "../ui/Page";
import { ReaderPicker } from "../ui/ReaderPicker";
import { SeriesTag } from "./Wishlist";
import { hitPick, pickable, pickKey, toggled, validateSearchSearch, type SearchParams, type View } from "./findLogic";
import { BulkBar, CardCover, ReadStamps, ReadToggle, SelectToggle, WhereLine, WishButton, useOnChange, useToast } from "./findParts";
import "../styles/find.css";

export { validateSearchSearch };
export type SearchSearch = SearchParams;

/** The common formats as chips (label, icon); the rest go in "More formats". */
const CHIPS: Record<string, [string, string]> = {
  book: ["Book", "book-open"],
  e_book: ["eBook", "book-marked"],
  e_audio: ["eAudio", "book-marked"],
  cd: ["CD", "book-marked"],
  dvd: ["DVD", "eye"],
  console_game: ["Console game", "gamepad-2"],
  tabletop_game: ["Board game", "dices"],
};
const VIEW_KEY = "voebb-search-view";

export function SearchPage() {
  const { t, nt } = useI18n();
  const params = useSearch({ strict: false }) as SearchParams;
  const navigate = useNavigate();
  const q = params.q ?? "";
  const format = params.format ?? "";
  const shelf = !!params.shelf;
  const pages = params.pages ?? 1;
  const view: View = params.view ?? ((localStorage.getItem(VIEW_KEY) as View | null) || "list");
  const { reader } = useReader();
  const [text, setText] = useState(q);
  const input = useRef<HTMLInputElement>(null);
  const query = useQuery(findSearchQuery({ q, format, shelf, pages, reader }));
  // the list stays while the next page loads (or fails: the error shows in place of "more")
  const [last, setLast] = useState<FindSearch | null>(null);
  if (query.data && query.data !== last) setLast(query.data);
  const same = !!last && last.q === q.trim().replace(/\s+/g, " ") && last.format === format && last.shelf === shelf;
  const data = query.data ?? (same && q ? last : undefined) ?? undefined;
  const [selecting, setSelecting] = useState(false);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [toast, setToast] = useToast();

  const go = (p: Partial<SearchParams>, replace = true) =>
    void navigate({
      to: "/search",
      search: (old: SearchParams) => {
        const next = { ...old, ...p };
        return {
          q: next.q || undefined,
          format: next.format || undefined,
          shelf: next.shelf || undefined,
          view: next.view,
          pages: next.pages && next.pages > 1 ? next.pages : undefined,
        };
      },
      replace,
    });

  // type ahead: the URL follows the field after a short pause (VÖBB is slow and throttled)
  useEffect(() => {
    if (text.trim() === q) return;
    const id = window.setTimeout(() => go({ q: text.trim(), pages: 1 }), 600);
    return () => window.clearTimeout(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [text, q]);
  useOnChange(q, () => setText(q));

  // "/" focuses the search box (desktop, like the web app)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement;
      if (e.key === "/" && !/input|textarea|select/i.test(el.tagName)) {
        e.preventDefault();
        input.current?.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const setView = (v: View) => {
    localStorage.setItem(VIEW_KEY, v);
    go({ view: v });
  };
  const results = data?.results ?? [];
  const keys = results.filter(pickable).map((h) => pickKey(hitPick(h)));
  const others = (data?.formats ?? []).filter((f) => !f.main).map((f) => f.key);
  const loadingMore = query.isFetching && !!data && data.pages < pages;

  return (
    <div className="fp fp-search">
      <TopBar title={t("Search")} />
      <div className="fp-bar">
        <form
          className="search-field fp-searchbox"
          role="search"
          onSubmit={(e) => {
            e.preventDefault();
            go({ q: text.trim(), pages: 1 }, false);
            input.current?.blur();
          }}
        >
          <Icon name="search" size={18} />
          <input
            ref={input}
            type="search"
            inputMode="search"
            enterKeyHint="search"
            autoComplete="off"
            autoFocus={!q && window.matchMedia?.("(min-width: 1024px)").matches}
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder={t("Title, author, keywords or ISBN")}
            aria-label={t("Search")}
          />
          {query.isFetching ? <Icon name="loader" size={16} className="spinning" /> : null}
          {text ? (
            <button type="button" className="icon-btn fp-clear" aria-label={t("Clear")} title={t("Clear")} onClick={() => (setText(""), go({ q: "", pages: 1 }))}>
              <Icon name="x" size={16} />
            </button>
          ) : null}
          <kbd className="fp-kbd">/</kbd>
          <button className="btn primary fp-go">{t("Search")}</button>
        </form>
        <div className="fp-tools">
          <div className="chips fp-chips" role="group" aria-label={t("Format")}>
            {data?.shelf_branches.length ? (
              <>
                <Chip active={shelf} onClick={() => go({ shelf: !shelf, pages: 1 })}>
                  <Icon name={shelf ? "check" : "map-pin"} size={14} />
                  {t("At my libraries")}
                </Chip>
                <span className="fp-chip-sep" aria-hidden="true" />
              </>
            ) : null}
            <Chip active={!format} onClick={() => go({ format: "", pages: 1 })}>
              {t("All formats")}
            </Chip>
            {Object.entries(CHIPS).map(([key, [label, icon]]) => (
              <Chip key={key} active={format === key} onClick={() => go({ format: key, pages: 1 })}>
                <Icon name={icon} size={14} />
                {t(label)}
              </Chip>
            ))}
            <label className={"chip fp-more-formats" + (others.includes(format) ? " active" : "")}>
              <select value={others.includes(format) ? format : ""} onChange={(e) => go({ format: e.target.value, pages: 1 })} aria-label={t("More formats")}>
                <option value="">{t("More formats")}</option>
                {others.map((f) => (
                  <option key={f} value={f}>
                    {t(f.replace(/_/g, " "))}
                  </option>
                ))}
              </select>
              <ChevronDown size={14} aria-hidden="true" />
            </label>
          </div>
          <ViewSwitch view={view} onChange={setView} />
        </div>
      </div>

      {data && q ? (
        <div className="fp-meta">
          <span className="fp-count">{nt("{n} result", "{n} results", results.length)}</span>
          <span className="muted fp-asof">{data.as_of_text}</span>
          <span className="fp-meta-right">
            <ViewSwitch view={view} onChange={setView} phone />
            {results.some(pickable) ? (
              <SelectToggle
                on={selecting}
                onChange={(on) => {
                  setSelecting(on);
                  setPicked(new Set());
                }}
              />
            ) : null}
          </span>
        </div>
      ) : null}
      <ReaderPicker />
      {data?.shelf_info ? <ShelfNote data={data} /> : null}
      {toast ? <Notice tone="info" icon="circle-check">{toast}</Notice> : null}
      {query.error && !data ? <Notice tone="bad">{query.error.message}</Notice> : null}

      {!q ? (
        <div className="fp-hint">
          <Empty icon="search" title={<Stamp tone="brand">{t("Search the catalogue")}</Stamp>}>
            <p>
              {t("Every VÖBB library at once: books, audiobooks, films and games.")}{" "}
              {t("A new search costs about 3 VÖBB requests; repeating it is free for a while.")}
            </p>
          </Empty>
        </div>
      ) : null}
      {data && q && !results.length && !query.isFetching ? (
        <div className="fp-hint">
          <Empty icon="search-x" title={<Stamp tone="ink">{t("Nothing found")}</Stamp>}>
            {shelf ? (
              <p>
                {t("Nothing on the shelf at your libraries among the hits checked.")}{" "}
                <button type="button" className="fp-link" onClick={() => go({ shelf: false, pages: 1 })}>
                  {t("Show every library")}
                </button>
              </p>
            ) : (
              <p>{t("Try fewer words, another spelling or all formats.")}</p>
            )}
          </Empty>
          <MoreRow data={data} loading={loadingMore} error={query.error?.message} onMore={() => go({ pages: data.pages + 1 })} onRetry={() => void query.refetch()} />
        </div>
      ) : null}

      {results.length ? (
        <section className={"fp-results fp-" + view}>
          {selecting ? (
            <BulkBar kind="item" keys={keys} picked={picked} setPicked={setPicked} picks={() => results.map(hitPick).filter((p) => picked.has(pickKey(p)))} onDone={setToast} />
          ) : null}
          {view === "cards" ? (
            <div className="fp-grid">
              {results.map((h, n) => (
                <HitCard key={(h.item_id || h.title) + n} hit={h} n={n + 1} selecting={selecting} picked={picked} setPicked={setPicked} />
              ))}
            </div>
          ) : (
            <ul className="sheet-list fp-rows">
              {results.map((h, n) => (
                <HitRow key={(h.item_id || h.title) + n} hit={h} n={n + 1} selecting={selecting} picked={picked} setPicked={setPicked} />
              ))}
            </ul>
          )}
          <MoreRow data={data!} loading={loadingMore} error={query.data ? undefined : query.error?.message} onMore={() => go({ pages: data!.pages + 1 })} onRetry={() => void query.refetch()} />
        </section>
      ) : null}
    </div>
  );
}

function ViewSwitch({ view, onChange, phone = false }: { view: View; onChange: (v: View) => void; phone?: boolean }) {
  const { t } = useI18n();
  return (
    <div className={"fp-seg" + (phone ? " fp-phone-only" : " fp-desk-only")} role="group" aria-label={t("View")}>
      {(["list", "cards"] as const).map((v) => (
        <button key={v} type="button" className={view === v ? "on" : ""} aria-pressed={view === v} onClick={() => onChange(v)} title={v === "list" ? t("List") : t("Cards")}>
          <Icon name={v === "list" ? "list" : "layout-grid"} size={15} />
          <span>{v === "list" ? t("List") : t("Cards")}</span>
        </button>
      ))}
    </div>
  );
}

/** "On the shelf at my libraries": what was checked and what was not. */
function ShelfNote({ data }: { data: FindSearch }) {
  const { t, nt } = useI18n();
  const s = data.shelf_info!;
  const short = (names: string[]) => names.map((n) => n.replace(/^[^:]+:\s*/, "")).join(", ");
  return (
    <Notice icon="map-pin">
      {nt("Checked {n} hit at your libraries: {branches}.", "Checked {n} hits at your libraries: {branches}.", s.scanned, { branches: short(s.checked) })}{" "}
      {s.more ? t("The lists go on: show more to check further hits.") + " " : null}
      {s.skipped.length ? t("Not checked: {branches} (at most {n} libraries per search).", { branches: short(s.skipped), n: s.checked.length }) + " " : null}
      {s.unknown
        ? nt(
            "{n} title shows no availability in the list (eMedia, for example) and is left out.",
            "{n} titles show no availability in the list (eMedia, for example) and are left out.",
            s.unknown,
          )
        : null}
    </Notice>
  );
}

/** "Show more results" with its cost, the error in its place, or "End of the list". */
function MoreRow({
  data,
  loading,
  error,
  onMore,
  onRetry,
}: {
  data: FindSearch;
  loading: boolean;
  error?: string;
  onMore: () => void;
  onRetry: () => void;
}) {
  const { t, nt } = useI18n();
  if (error)
    return (
      <div className="fp-more" role="status">
        <span className="bad">
          <Icon name="circle-alert" size={16} /> {error}
        </span>
        <button className="btn small" onClick={onRetry}>
          {t("Try again")}
        </button>
      </div>
    );
  if (data.more)
    return (
      <div className="fp-more">
        <button className="btn soft" onClick={onMore} disabled={loading}>
          {loading ? <Icon name="loader" size={16} className="spinning" /> : <ChevronDown size={16} aria-hidden="true" />}
          <span>{t("Show more results")}</span>
        </button>
        <span className="muted small">
          {data.more_cost ? nt("about {n} VÖBB request", "about {n} VÖBB requests", data.more_cost) : t("already loaded, free")}
        </span>
      </div>
    );
  if (data.pages > 1 || data.shelf)
    return (
      <div className="fp-more end">
        <span className="muted">{t("End of the list")}</span>
      </div>
    );
  return null;
}

type RowProps = { hit: FindHit; n: number; selecting: boolean; picked: Set<string>; setPicked: (s: Set<string>) => void };

function Tick({ hit, picked, setPicked }: Omit<RowProps, "n" | "selecting">) {
  const { t } = useI18n();
  const key = pickKey(hitPick(hit));
  return (
    <label className="fp-tick" title={t("Select")}>
      <input type="checkbox" checked={picked.has(key)} onChange={() => setPicked(toggled(picked, key))} aria-label={t("Select") + ": " + hit.title} />
    </label>
  );
}

function useItemLink(hit: FindHit) {
  const qc = useQueryClient();
  const { reader } = useReader();
  return () => hit.item_id && void qc.prefetchQuery(findItemQuery(hit.item_id, reader));
}

function Actions({ hit }: { hit: FindHit }) {
  const { t } = useI18n();
  if (hit.series_record)
    return (
      <Link to="/series" search={{ name: hit.series_name, author: hit.first_author || undefined }} className="btn small soft">
        <Icon name="library-big" size={15} />
        <span>{t("All volumes")}</span>
      </Link>
    );
  return (
    <>
      {!hit.game ? <ReadToggle book={{ item_id: hit.item_id, isbn: hit.isbn, title: hit.full_title, author: hit.author }} marked={hit.marked} /> : null}
      {hit.item_id ? (
        <WishButton target={{ item_id: hit.item_id, title: hit.full_title, author: hit.author, series: hit.series, number: hit.number }} wishedBy={hit.wished_by} />
      ) : null}
    </>
  );
}

function HitRow({ hit: h, n, selecting, picked, setPicked }: RowProps) {
  const { t } = useI18n();
  const prefetch = useItemLink(h);
  return (
    <li className={"row fp-hit" + (h.available === false ? " is-off" : "")} id={`hit-${n}`}>
      {selecting && pickable(h) ? <Tick hit={h} picked={picked} setPicked={setPicked} /> : null}
      <Cover cover={h.isbn || null} media={h.media_type} vt={h.item_id} />
      <span className="row-text">
        <span className="fp-title-line">
          {h.item_id ? (
            <Link to="/item/$id" params={{ id: h.item_id }} className="row-title stretch" viewTransition onMouseEnter={prefetch} onTouchStart={prefetch}>
              <Icon name={mediaIcon(h.media_type)} size={14} className="fp-media-ico" />
              {h.title}
            </Link>
          ) : (
            <span className="row-title">{h.title}</span>
          )}
          <ReadStamps read={h.read} seed={h.item_id} />
        </span>
        {h.series ? <SeriesTag name={h.series} author={h.first_author} number={h.number} /> : null}
        <span className="row-sub">
          {h.author ? <span>{h.author}</span> : null}
          {h.year ? <span>{h.year}</span> : null}
          <span className="media">{h.media_type || t("Book")}</span>
          {h.platform ? <span className="platform">{h.platform}</span> : null}
        </span>
        {!h.series_record ? (
          <span className="row-sub">
            <WhereLine where={h.where} available={h.available} availability={h.availability} />
          </span>
        ) : null}
      </span>
      <span className="fp-acts">
        <Actions hit={h} />
      </span>
      <Icon name="chevron-right" size={18} className="fp-chev" />
    </li>
  );
}

function HitCard({ hit: h, n, selecting, picked, setPicked }: RowProps) {
  const { t } = useI18n();
  const prefetch = useItemLink(h);
  return (
    <article className={"fp-card" + (h.available === false ? " is-off" : "")} id={`hit-${n}`}>
      {selecting && pickable(h) ? <Tick hit={h} picked={picked} setPicked={setPicked} /> : null}
      <Link to="/item/$id" params={{ id: h.item_id }} className="fp-card-cover" tabIndex={-1} aria-hidden="true" onMouseEnter={prefetch}>
        <CardCover
          isbn={h.isbn}
          title={h.title}
          media={h.media_type}
          platform={h.platform}
          chip={
            <span className="fp-media-chip">
              <Icon name={mediaIcon(h.media_type)} size={12} />
              {h.media_type || t("Book")}
            </span>
          }
        />
      </Link>
      <div className="fp-card-body">
        <Link to="/item/$id" params={{ id: h.item_id }} className="fp-card-title" onMouseEnter={prefetch}>
          {h.title}
        </Link>
        {h.series ? <SeriesTag name={h.series} author={h.first_author} number={h.number} /> : null}
        <span className="fp-sub">{[h.author, h.year].filter(Boolean).join(" · ")}</span>
        {!h.series_record ? <WhereLine where={h.where} available={h.available} availability={h.availability} /> : null}
        <div className="fp-stamps">
          <ReadStamps read={h.read} seed={h.item_id} />
        </div>
        <div className="fp-card-acts">
          <Actions hit={h} />
        </div>
      </div>
    </article>
  );
}
