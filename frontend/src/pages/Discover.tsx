import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { UserPlus } from "lucide-react";
import { useState } from "react";
import { discoverQuery, followAuthor, refetchFind, unfollowAuthor, type BookCard, type Discover } from "../api/find";
import { useReader } from "../hooks/reader";
import { useI18n } from "../i18n";
import { Icon } from "../ui/Icon";
import { Empty, Notice, Stamp, TopBar } from "../ui/Page";
import { ReaderPicker } from "../ui/ReaderPicker";
import { bookPick, pickKey, toggled, validateDiscoverSearch, type DiscoverParams } from "./findLogic";
import { BookHeart, BulkBar, CardCover, ReadStamps, ReadToggle, SelectToggle, useOnChange, useToast } from "./findParts";
import "../styles/find.css";

export { validateDiscoverSearch };

/** Book search in DNB / Open Library (free, no VÖBB request), followed authors, and the
 * way to a book page ("Check VÖBB": one catalogue search). */
export function DiscoverPage() {
  const { t, nt } = useI18n();
  const p = useSearch({ strict: false }) as DiscoverParams;
  const navigate = useNavigate();
  const { reader } = useReader();
  const args = { q: p.q ?? "", author: p.author ?? "", subject: p.subject ?? "", similar: p.similar ?? "", language: p.language ?? "" };
  const { data, error, isFetching } = useQuery(discoverQuery(args, reader));
  const [text, setText] = useState(args.q);
  useOnChange(args.q, () => setText(args.q));
  const [selecting, setSelecting] = useState(false);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [toast, setToast] = useToast();
  const go = (next: DiscoverParams) =>
    void navigate({
      to: "/discover",
      search: Object.fromEntries(Object.entries(next).filter(([, v]) => v)) as DiscoverParams,
    });
  const results = data?.results ?? null;
  const keys = (results ?? []).map((b) => pickKey(bookPick(b)));

  return (
    <div className="fp fp-discover">
      <TopBar title={t("Discover")} sub={t("free · no VÖBB requests")} />
      <p className="muted small pad fp-desk-only">
        {t('Searches the German National Library and Open Library - free, no VÖBB requests. "Check VÖBB" asks the library catalogue for one book.')}
      </p>
      <div className="fp-bar">
        <form
          className="fp-disc-form"
          role="search"
          onSubmit={(e) => {
            e.preventDefault();
            go({ ...args, q: text.trim(), similar: "" });
          }}
        >
          <span className="search-field fp-searchbox">
            <Icon name="search" size={18} />
            <input
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder={t("Author, title or ISBN")}
              aria-label={t("Find books")}
              enterKeyHint="search"
              autoComplete="off"
            />
            {isFetching ? <Icon name="loader" size={16} className="spinning" /> : null}
            {text ? (
              <button type="button" className="icon-btn fp-clear" aria-label={t("Clear")} onClick={() => (setText(""), go({ ...args, q: "" }))}>
                <Icon name="x" size={16} />
              </button>
            ) : null}
          </span>
          <span className="fp-seg" role="group" aria-label={t("Find")}>
            <button type="button" className="on" aria-pressed="true">
              {t("Books")}
            </button>
            <Link to="/series" className="fp-seg-link">
              {t("Series")}
            </Link>
          </span>
          <select className="fp-lang" value={args.language} onChange={(e) => go({ ...args, language: e.target.value })} aria-label={t("Language")}>
            <option value="">{t("any language")}</option>
            {Object.entries(data?.languages ?? {}).map(([code, label]) => (
              <option key={code} value={code} lang={code}>
                {label}
              </option>
            ))}
          </select>
          <button className="btn primary">{t("Find books")}</button>
        </form>
        {args.author || args.subject || args.similar ? (
          <div className="chips fp-filters">
            {args.author ? (
              <button type="button" className="chip active" title={t("Remove")} onClick={() => go({ ...args, author: "" })}>
                {t("Author")}: {args.author} <Icon name="x" size={13} />
              </button>
            ) : null}
            {args.subject ? (
              <button type="button" className="chip active" title={t("Remove")} onClick={() => go({ ...args, subject: "" })}>
                {t("Subject")}: {args.subject} <Icon name="x" size={13} />
              </button>
            ) : null}
            {args.similar ? (
              <button type="button" className="chip active" title={t("Remove")} onClick={() => go({})}>
                {t("similar to ISBN {isbn}", { isbn: args.similar })} <Icon name="x" size={13} />
              </button>
            ) : null}
          </div>
        ) : null}
      </div>

      <Follows data={data} author={args.author} />

      {error && !data ? <Notice tone="bad">{error.message}</Notice> : null}
      {toast ? <Notice icon="circle-check">{toast}</Notice> : null}
      {results ? (
        <>
          <div className="fp-meta">
            <span className="fp-count">
              {nt("{n} book", "{n} books", results.length)}
              {args.similar ? " " + t("similar to ISBN {isbn}", { isbn: args.similar }) : ""}
              {args.language && data?.languages[args.language] ? " · " + data.languages[args.language] : ""}
            </span>
            <span className="fp-meta-right">
              {results.length ? (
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
          <ReaderPicker />
          {!results.length ? (
            <Empty icon="search-x" title={<Stamp tone="ink">{t("Nothing found")}</Stamp>}>
              <p>{t("Try fewer words or another spelling.")}</p>
            </Empty>
          ) : (
            <section className="fp-results fp-cards">
              {selecting ? (
                <BulkBar
                  kind="book"
                  keys={keys}
                  picked={picked}
                  setPicked={setPicked}
                  picks={() => results.map(bookPick).filter((x) => picked.has(pickKey(x)))}
                  onDone={setToast}
                  max={data?.bulk_max}
                />
              ) : null}
              <div className="fp-grid">
                {results.map((b, n) => (
                  <Card key={(b.isbn || b.title) + n} book={b} selecting={selecting} picked={picked} setPicked={setPicked} />
                ))}
              </div>
            </section>
          )}
        </>
      ) : null}
    </div>
  );
}

/** Followed authors of everyone (× per reader), and "Follow" for the "For" reader. */
function Follows({ data, author }: { data: Discover | undefined; author: string }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const { reader } = useReader();
  const [name, setName] = useState(author);
  useOnChange(author, () => setName(author));
  const follow = useMutation({
    mutationFn: () => followAuthor(reader, name),
    onSuccess: () => setName(""),
    onSettled: () => refetchFind(qc),
  });
  const unfollow = useMutation({
    mutationFn: (v: { reader: string; name: string }) => unfollowAuthor(v.reader, v.name),
    onSettled: () => refetchFind(qc),
  });
  return (
    <section className="fp-follows">
      <div className="fp-follows-head">
        <UserPlus size={17} aria-hidden="true" />
        <b>{t("Followed authors")}</b>
        <span className="muted small">{t("New titles by these authors are looked up weekly and announced (Home Assistant / ntfy).")}</span>
      </div>
      <div className="fp-follow-chips">
        {(data?.follows ?? []).map((a) => (
          <span className="fp-follow" key={a.name}>
            <Link to="/discover" search={{ author: a.name }}>
              {a.name}
            </Link>
            {a.readers.map((r) => (
              <span className="fp-follow-who" key={r.id}>
                {r.name}
                <button
                  type="button"
                  className="fp-x"
                  title={t("Stop following") + " · " + r.name}
                  aria-label={t("Stop following") + " · " + r.name}
                  disabled={unfollow.isPending}
                  onClick={() => unfollow.mutate({ reader: r.id, name: a.name })}
                >
                  <Icon name="x" size={13} />
                </button>
              </span>
            ))}
          </span>
        ))}
        {data && !data.follows.length ? <span className="muted">{t("nobody yet")}</span> : null}
        <form
          className="fp-add-follow"
          onSubmit={(e) => {
            e.preventDefault();
            if (name.trim()) follow.mutate();
          }}
        >
          <Icon name="plus" size={14} />
          <input value={name} onChange={(e) => setName(e.target.value)} placeholder={t("Author's name")} aria-label={t("Author's name")} required />
          <button className="btn small primary" disabled={follow.isPending}>
            {t("Follow")}
          </button>
        </form>
      </div>
      {follow.isError ? <p className="bad small">{follow.error.message}</p> : null}
    </section>
  );
}

function Card({
  book: b,
  selecting,
  picked,
  setPicked,
}: {
  book: BookCard;
  selecting: boolean;
  picked: Set<string>;
  setPicked: (s: Set<string>) => void;
}) {
  const { t } = useI18n();
  const author = b.authors[0] ?? "";
  const bk = { isbn: b.isbn, title: b.title, author };
  const key = pickKey(bookPick(b));
  const link = { isbn: b.isbn || undefined, title: b.title, author: author || undefined };
  return (
    <article className="fp-card">
      {selecting ? (
        <label className="fp-tick" title={t("Select")}>
          <input type="checkbox" checked={picked.has(key)} onChange={() => setPicked(toggled(picked, key))} aria-label={t("Select") + ": " + b.title} />
        </label>
      ) : null}
      <Link to="/book" search={link} className="fp-card-cover" tabIndex={-1} aria-hidden="true">
        <CardCover isbn={b.isbn} title={b.title} author={author} />
      </Link>
      <div className="fp-card-body">
        <Link to="/book" search={link} className="fp-card-title" title={b.subtitle ? `${b.title} : ${b.subtitle}` : undefined}>
          {b.title}
        </Link>
        {b.subtitle ? <span className="fp-sub fp-subtitle">{b.subtitle}</span> : null}
        <span className="fp-sub">
          {[b.authors.join(", "), b.year, b.series ? `${b.series} ${b.series_number}`.trim() : ""].filter(Boolean).join(" · ")}
        </span>
        <div className="fp-stamps">
          <ReadStamps read={b.read} seed={b.isbn || b.title} />
        </div>
        <div className="fp-card-acts">
          <Link to="/book" search={link} className="btn small" title={t("One catalogue search (about 3 VÖBB requests)")}>
            <Icon name="search" size={15} />
            <span>{t("Check VÖBB")}</span>
          </Link>
          <BookHeart book={bk} wishedBy={b.wished_by} />
          <ReadToggle book={bk} marked={b.marked} />
        </div>
      </div>
    </article>
  );
}
