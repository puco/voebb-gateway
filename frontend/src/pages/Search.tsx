import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { useEffect, useRef, useState } from "react";
import { itemQuery, searchQuery } from "../api/queries";
import type { Hit } from "../api/types";
import { readerName, useReader } from "../hooks/reader";
import { useI18n } from "../i18n";
import { Cover, mediaIcon } from "../ui/Cover";
import { Icon } from "../ui/Icon";
import { Chip, Empty, Notice, TopBar } from "../ui/Page";
import { ReaderPicker } from "../ui/ReaderPicker";
import { WishHeart } from "../ui/WishHeart";

export type SearchSearch = { q?: string; format?: string };

export function validateSearchSearch(s: Record<string, unknown>): SearchSearch {
  return {
    q: typeof s.q === "string" && s.q ? s.q : undefined,
    format: typeof s.format === "string" && s.format ? s.format : undefined,
  };
}

const FORMATS: [string, string][] = [
  ["book", "Books"],
  ["e_book", "eBooks"],
  ["e_audio", "eAudio"],
  ["cd", "CDs"],
  ["dvd", "DVDs"],
  ["console_game", "Console games"],
  ["tabletop_game", "Board games"],
];

export function SearchPage() {
  const { t, nt } = useI18n();
  const params = useSearch({ strict: false }) as SearchSearch;
  const navigate = useNavigate();
  const q = params.q ?? "";
  const format = params.format ?? "";
  const [text, setText] = useState(q);
  const [pages, setPages] = useState(1);
  const input = useRef<HTMLInputElement>(null);
  const { data, isFetching, error } = useQuery(searchQuery(q, format, pages));
  const { readers } = useReader();

  // type ahead: the URL follows the field after a short pause (VÖBB is slow and throttled)
  useEffect(() => {
    if (text.trim() === q) return;
    const id = window.setTimeout(() => {
      setPages(1);
      void navigate({ to: "/search", search: { q: text.trim() || undefined, format: format || undefined }, replace: true });
    }, 600);
    return () => window.clearTimeout(id);
  }, [text, q, format, navigate]);

  const setFormat = (f: string) => {
    setPages(1);
    void navigate({ to: "/search", search: { q: q || undefined, format: f || undefined }, replace: true });
  };

  return (
    <>
      <TopBar title={t("Search")} />
      <form
        className="search-field"
        role="search"
        onSubmit={(e) => {
          e.preventDefault();
          setPages(1);
          void navigate({ to: "/search", search: { q: text.trim() || undefined, format: format || undefined } });
          input.current?.blur();
        }}
      >
        <Icon name="search" size={18} />
        <input
          ref={input}
          type="search"
          inputMode="search"
          enterKeyHint="search"
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder={t("Title, author, ISBN ...")}
          aria-label={t("Search the catalogue")}
        />
        {isFetching ? <Icon name="loader" size={16} className="spinning" /> : null}
      </form>
      <div className="chips">
        <Chip active={!format} onClick={() => setFormat("")}>
          {t("All")}
        </Chip>
        {FORMATS.map(([id, label]) => (
          <Chip key={id} active={format === id} onClick={() => setFormat(id)}>
            {t(label)}
          </Chip>
        ))}
      </div>
      <ReaderPicker />
      {error ? <Notice tone="bad">{error.message}</Notice> : null}
      {!q ? <Empty icon="search" title={t("Search the VÖBB catalogue.")} /> : null}
      {data && q && !data.results.length && !isFetching ? <Empty icon="search-x" title={t("Nothing found.")} /> : null}
      {data && data.results.length ? (
        <>
          <p className="muted small pad">{nt("{n} hit", "{n} hits", data.results.length)}</p>
          <ul className="sheet-list">
            {data.results.map((h) => (
              <HitRow key={h.item_id || h.title} hit={h} readerNames={(ids) => ids.map((id) => readerName(readers, id))} />
            ))}
          </ul>
          {data.more ? (
            <div className="pad center">
              <button className="btn" disabled={isFetching} onClick={() => setPages((p) => p + 1)}>
                {t("Show more")}
              </button>
            </div>
          ) : null}
        </>
      ) : null}
    </>
  );
}

function HitRow({ hit: h, readerNames }: { hit: Hit; readerNames: (ids: string[]) => string[] }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const { reader } = useReader();
  const prefetch = () => h.item_id && void qc.prefetchQuery(itemQuery(h.item_id, reader));
  return (
    <li className="row">
      <div className="row-main">
        <Cover cover={h.isbn || null} media={h.media_type} vt={h.item_id} />
        <span className="row-text">
          {h.item_id ? (
            <Link
              to="/item/$id"
              params={{ id: h.item_id }}
              className="row-title stretch"
              viewTransition
              onMouseEnter={prefetch}
              onTouchStart={prefetch}
            >
              {h.title}
            </Link>
          ) : (
            <span className="row-title">{h.title}</span>
          )}
          <span className="row-sub">
            {h.author ? <span>{h.author}</span> : null}
            {h.year ? <span>{h.year}</span> : null}
            <span className="media">
              <Icon name={mediaIcon(h.media_type)} size={12} /> {h.media_type}
            </span>
            {h.available === true ? <span className="ok">{t("available somewhere")}</span> : null}
            {h.available === false ? <span className="muted">{t("all lent")}</span> : null}
            {h.read_by.length ? (
              <span className="read-note">
                <Icon name="history" size={12} /> {t("read by {who}", { who: readerNames(h.read_by).join(", ") })}
              </span>
            ) : null}
          </span>
        </span>
      </div>
      {h.item_id ? (
        <WishHeart target={{ item_id: h.item_id, title: h.title, author: h.author }} wishedBy={h.wished_by} />
      ) : null}
    </li>
  );
}
