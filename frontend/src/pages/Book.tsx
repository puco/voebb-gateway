import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useSearch } from "@tanstack/react-router";
import { ArrowRight, UserPlus } from "lucide-react";
import { bookQuery, discoverQuery, followAuthor, refetchFind, type BookPage, type BookVersion } from "../api/find";
import { useReader } from "../hooks/reader";
import { useI18n } from "../i18n";
import { Cover, mediaIcon } from "../ui/Cover";
import { Icon } from "../ui/Icon";
import { Empty, Notice, Section, Stamp, TopBar } from "../ui/Page";
import { ReaderPicker } from "../ui/ReaderPicker";
import { validateBookSearch, type BookParams } from "./findLogic";
import { BookHeart, CardCover, ReadDate, ReadNotes, ReadStamps, ReadToggle, WhereLine, WishButton, tilt } from "./findParts";
import "../styles/find.css";

export { validateBookSearch };

/** One book from the metadata (DNB / Open Library), and whether VÖBB has it: one
 * catalogue search, all its VÖBB versions, "More like this" (metadata only). */
export function BookPage() {
  const { t } = useI18n();
  const p = useSearch({ strict: false }) as BookParams;
  const { reader } = useReader();
  const args = { isbn: p.isbn ?? "", title: p.title ?? "", author: p.author ?? "" };
  const { data, error, isPending } = useQuery(bookQuery(args, reader));
  const author = data?.book.authors[0] ?? args.author;
  return (
    <div className="fp fp-book">
      <TopBar title={t("Book")} back>
        <Link className="btn small fp-desk-only" to="/discover" search={author ? { author } : {}}>
          <Icon name="arrow-left" size={15} />
          {t("Discover")}
          {author ? ` · ${author}` : ""}
        </Link>
      </TopBar>
      {!args.isbn && !args.title ? <Empty icon="search-x" title={t("Give an ISBN or a title.")} /> : null}
      {error && !data ? <Notice tone="bad">{error.message}</Notice> : null}
      {isPending && (args.isbn || args.title) ? (
        <p className="muted pad">
          <Icon name="loader" size={14} className="spinning" /> {t("One catalogue search (about 3 VÖBB requests)")}
        </p>
      ) : null}
      {data ? <BookView data={data} /> : null}
    </div>
  );
}

function BookView({ data }: { data: BookPage }) {
  const { t, nt } = useI18n();
  const b = data.book;
  const author = b.authors[0] ?? "";
  const bk = { isbn: b.isbn, title: b.title, author };
  const meta = [b.publisher, b.year ? String(b.year) : "", b.page_count ? nt("{n} page", "{n} pages", b.page_count) : "", b.isbn ? `ISBN ${b.isbn}` : ""];
  const tone = data.status === "mine" || data.status === "now" ? "ok" : data.status === "other" ? "warn" : "muted";
  return (
    <>
      <div className="fp-detail">
        <div className="fp-detail-cover">
          {b.isbn ? (
            <a href={`/web/cover/${encodeURIComponent(b.isbn)}`} target="_blank" rel="noreferrer" tabIndex={-1}>
              <Cover cover={b.isbn} className="cover hero" />
            </a>
          ) : (
            <Cover cover={null} className="cover hero" />
          )}
          <div className="fp-detail-stamps">
            <ReadStamps read={data.read} seed={b.isbn || b.title} />
          </div>
        </div>
        <div className="fp-detail-main">
          <h1 className="fp-h1">
            <span>{b.title}</span>
          </h1>
          <p className="fp-authors">
            {b.authors.map((a, n) => (
              <span key={a}>
                <Link to="/discover" search={{ author: a }}>
                  {a}
                </Link>
                {n < b.authors.length - 1 ? ", " : ""}
              </span>
            ))}
            {author ? <FollowChip author={author} following={data.following} /> : null}
          </p>
          {b.subtitle ? <p className="fp-subtitle">{b.subtitle}</p> : null}
          <p className="muted fp-detail-meta">{meta.filter(Boolean).join(" · ")}</p>
          {b.series ? (
            <div className="fp-detail-chips">
              <Link className="series-tag" to="/series" search={{ name: b.series, author: author || undefined }}>
                <Icon name="library-big" size={12} /> {t("Series: {series}", { series: `${b.series} ${b.series_number}`.trim() })}
              </Link>
            </div>
          ) : null}
        </div>
        <div className="fp-detail-body">
          <ReaderPicker />
          <ReadNotes read={data.read} />
          {data.marked ? <ReadDate markKey={data.marked} readOn={data.marked_on} /> : null}
          {b.description ? <p className="fp-desc">{b.description}</p> : null}
          {b.subjects.length ? (
            <div className="fp-detail-chips">
              {b.subjects.map((s) => (
                <Link key={s} className="chip" to="/discover" search={{ subject: s }}>
                  {s}
                </Link>
              ))}
            </div>
          ) : null}
          <section className={"fp-avail-card fp-book-avail " + tone}>
            <p className={"fp-avail-big " + tone}>
              <span className={"fp-dot " + tone} />
              <span>{statusText(data, t)}</span>
              {data.where_mine.length ? <span className="fp-where-mine">{data.where_mine.map((n) => n.replace(/^[^:]+:\s*/, "")).join(", ")}</span> : null}
              {data.versions.length ? (
                <span className="muted small">
                  {nt("{n} record in the catalogue", "{n} records in the catalogue", data.versions.length)}
                </span>
              ) : null}
            </p>
            <div className="fp-avail-acts">
              <BookHeart book={bk} wishedBy={data.wished_by} label />
              <ReadToggle book={bk} marked={data.marked} full />
            </div>
          </section>
        </div>
      </div>
      {data.versions.length ? <Versions data={data} /> : null}
      {data.note && data.checked ? <p className="muted small pad">{data.note}</p> : null}
      {b.isbn ? <MoreLikeThis isbn={b.isbn} /> : null}
    </>
  );
}

function statusText(d: BookPage, t: (m: string) => string): string {
  switch (d.status) {
    case "not_checked":
      return d.note || t("VÖBB was not checked.");
    case "not_found":
      return t("Not in the VÖBB catalogue (searched for title and author).");
    case "mine":
      return t("Available now at your libraries");
    case "other":
      return t("Available only at other VÖBB libraries");
    case "now":
      return t("Available now");
    case "none":
      return t("In the catalogue, nothing reported available");
    default:
      return t("In the catalogue");
  }
}

function FollowChip({ author, following }: { author: string; following: boolean }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const { reader } = useReader();
  const follow = useMutation({ mutationFn: () => followAuthor(reader, author), onSettled: () => refetchFind(qc) });
  if (following || follow.isSuccess)
    return (
      <span className="series-tag fp-following">
        <Icon name="check" size={12} /> {t("Following")}
      </span>
    );
  return (
    <button
      type="button"
      className="chip fp-follow"
      disabled={follow.isPending}
      title={t("New titles are looked up weekly and announced (Home Assistant / ntfy).")}
      onClick={() => follow.mutate()}
    >
      <UserPlus size={14} aria-hidden="true" />
      {t("Follow")}
    </button>
  );
}

/** Every VÖBB record of the work: "Books", then "Other formats", each with a ♡. */
function Versions({ data }: { data: BookPage }) {
  const { t } = useI18n();
  const author = data.book.authors[0] ?? "";
  const groups: [string, BookVersion[]][] = [
    [t("Books"), data.versions.filter((v) => v.print)],
    [t("Other formats"), data.versions.filter((v) => !v.print)],
  ];
  return (
    <section className="fp-editions">
      <Section title={t("At VÖBB · all editions")} right={<span className="muted">{data.as_of_text}</span>} />
      {groups
        .filter(([, list]) => list.length)
        .map(([label, list]) => (
          <div key={label}>
            <div className="fp-ed-group">{label}</div>
            <ul className="sheet-list">
              {list.map((v) => (
                <li className={"row fp-ed" + (v.this ? " this" : "")} key={v.item_id}>
                  <span className="fp-ed-media">
                    <Icon name={mediaIcon(v.media_type)} size={16} />
                    <span>{v.media_type || t("Book")}</span>
                  </span>
                  <span className="row-text">
                    <Link to="/item/$id" params={{ id: v.item_id }} className="row-title stretch">
                      {v.title}
                    </Link>
                    {v.this ? (
                      <span>
                        <Stamp tone="brand" tilt={tilt(v.item_id)}>
                          {t("this edition")}
                        </Stamp>
                      </span>
                    ) : null}
                    <span className="row-sub">
                      {[v.year, v.author, v.isbn ? `ISBN ${v.isbn}` : ""].filter(Boolean).join(" · ")}
                    </span>
                    <span className="row-sub">
                      <WhereLine where={v.where} available={v.available} availability={v.availability} />
                    </span>
                  </span>
                  <span className="fp-acts">
                    <WishButton target={{ item_id: v.item_id, title: data.book.title, author }} wishedBy={v.wished_by} />
                    <Link to="/item/$id" params={{ id: v.item_id }} className="btn small fp-desk-only">
                      <ArrowRight size={15} aria-hidden="true" />
                      <span>{t("Record")}</span>
                    </Link>
                  </span>
                </li>
              ))}
            </ul>
          </div>
        ))}
    </section>
  );
}

/** "More like this": books with the same subject (metadata only, no VÖBB request). */
function MoreLikeThis({ isbn }: { isbn: string }) {
  const { t } = useI18n();
  const { reader } = useReader();
  const { data } = useQuery(discoverQuery({ q: "", author: "", subject: "", similar: isbn, language: "" }, reader));
  const books = data?.similar === isbn ? (data.results ?? []) : [];
  if (!books.length) return null;
  return (
    <section className="fp-more-like">
      <Section title={t("More like this")} />
      <div className="fp-strip">
        {books.slice(0, 10).map((b) => (
          <Link
            key={b.isbn || b.title}
            to="/book"
            search={{ isbn: b.isbn || undefined, title: b.title, author: b.authors[0] || undefined }}
            className="fp-strip-book"
          >
            <CardCover isbn={b.isbn} title={b.title} author={b.authors[0]} />
            <span className="fp-strip-title">{b.title}</span>
          </Link>
        ))}
      </div>
    </section>
  );
}
