import { useQuery } from "@tanstack/react-query";
import { useParams } from "@tanstack/react-router";
import { itemQuery } from "../api/queries";
import { readerName, useReader } from "../hooks/reader";
import { useI18n } from "../i18n";
import { Cover } from "../ui/Cover";
import { Icon } from "../ui/Icon";
import { Notice, Section, Stamp, TopBar } from "../ui/Page";
import { ReaderPicker } from "../ui/ReaderPicker";
import { WishHeart } from "../ui/WishHeart";
import { SeriesTag, shortBranch } from "./Wishlist";

const KIND_TONE: Record<string, string> = { ok: "ok", magazin: "brand", lent: "ink", off: "ink" };

export function ItemPage() {
  const { id } = useParams({ strict: false }) as { id: string };
  const i18n = useI18n();
  const { t } = i18n;
  const { reader, readers } = useReader();
  const { data, error, isPending } = useQuery(itemQuery(id, reader));
  const mine = data?.copies.filter((c) => c.mine) ?? [];
  const others = data?.copies.filter((c) => !c.mine) ?? [];
  const isbn = data?.isbn || null;
  return (
    <>
      <TopBar title={t("Title")} back>
        {data ? (
          <WishHeart
            target={{ item_id: data.item_id, title: data.title, author: data.author, series: data.series, number: data.number }}
            wishedBy={data.wished_by}
          />
        ) : null}
        {data?.url ? (
          <a className="icon-btn" href={data.url} target="_blank" rel="noreferrer" aria-label={t("Open in VÖBB")}>
            <Icon name="external-link" size={18} />
          </a>
        ) : null}
      </TopBar>
      <div className="item-head">
        <Cover cover={isbn} media={data?.media_type} className="cover hero" vt={id} />
        <div>
          <h2 className="item-title">{data?.title ?? (isPending ? "…" : id)}</h2>
          {data?.author ? <p className="muted">{data.author}</p> : null}
          <p className="muted small">{[data?.media_type, data?.year].filter(Boolean).join(" · ")}</p>
          {data?.series ? <SeriesTag name={data.series} author={data.author} number={data.number} /> : null}
          {data?.wished_by.length ? (
            <p className="small">
              <Icon name="heart" size={12} /> {data.wished_by.map((r) => readerName(readers, r)).join(", ")}
            </p>
          ) : null}
        </div>
      </div>
      {data?.read.length ? (
        <Notice icon="history">
          {data.read
            .map((r) =>
              r.kind === "now"
                ? t("{who} has it now", { who: readerName(readers, r.reader) })
                : r.kind === "marked"
                  ? t("{who} marked it as read", { who: readerName(readers, r.reader) })
                  : t("{who} borrowed it before", { who: readerName(readers, r.reader) }),
            )
            .join(" · ")}
        </Notice>
      ) : null}
      <ReaderPicker />
      {error && !data ? <Notice tone="bad">{error.message}</Notice> : null}
      {mine.length ? (
        <>
          <Section title={t("At your libraries")} />
          {copyList(mine)}
        </>
      ) : null}
      {others.length ? (
        <>
          <Section title={`${t("Other libraries")} · ${others.length}`} />
          {copyList(others)}
        </>
      ) : null}
      {data && !data.copies.length ? <p className="muted pad">{t("No copies in VÖBB.")}</p> : null}
    </>
  );

  function copyList(copies: NonNullable<typeof data>["copies"]) {
    return (
      <ul className="sheet-list">
        {copies.map((c, n) => (
          <li className="row copy-row" key={c.branch + c.shelf_mark + n}>
            <span className="row-text">
              <span className="row-title">{shortBranch(c.branch)}</span>
              <span className="row-sub">
                <Stamp tone={KIND_TONE[c.kind]}>{c.text}</Stamp>
                {c.km !== null && c.km !== undefined ? <span>{c.km.toFixed(1)} km</span> : null}
                {c.hours ? <span className="muted">{c.hours}</span> : null}
              </span>
            </span>
            {c.shelf_mark ? <span className="sig">{c.shelf_mark}</span> : null}
          </li>
        ))}
      </ul>
    );
  }
}
