/** Loans on a desktop, like the web app's dashboard: the list as a table (dashboard.html
 * "loan-row") and the cover cards (_loan.html "loan_card"), with the ✓ Read toggle. */
import { Link } from "@tanstack/react-router";
import type { LoanExtra } from "../api/loans";
import { useLoanReadMark } from "../api/reading";
import type { Loan } from "../api/types";
import { useReader, readerName } from "../hooks/reader";
import { useSession } from "../hooks/session";
import { useI18n, type I18n } from "../i18n";
import { Cover } from "../ui/Cover";
import { Icon } from "../ui/Icon";
import { Stamp } from "../ui/Page";
import { ddmm, dueTone, jacketColor, MEDIA_ICONS, mediaKind } from "./loansFilter";

/** "in 2 days" / "1 day overdue" / "due today" (short: "2 days" / "overdue"). */
export function dueRel(loan: Loan, { t, nt }: I18n, short = false): string {
  const d = loan.days_left;
  if (d === null || d === undefined) return "";
  if (d < 0) return short ? t("overdue") : nt("{n} day overdue", "{n} days overdue", -d);
  if (d === 0) return t("due today");
  return short ? nt("{n} day", "{n} days", d) : nt("in {n} day", "in {n} days", d);
}

/** Whom a card's ✓ Read is for: its only reader, else the "For" person. */
export function useReadFor(card: string): string {
  const session = useSession();
  const { reader } = useReader();
  const own = (session?.readers ?? []).filter((r) => r.cards.includes(card));
  return own.length === 1 ? own[0].id : reader;
}

export function ReadTick({ loan, extra, full = false }: { loan: Loan; extra?: LoanExtra; full?: boolean }) {
  const { t } = useI18n();
  const session = useSession();
  const reader = useReadFor(loan.card);
  const mark = useLoanReadMark();
  if (!extra?.readable || !reader) return null;
  const key = extra.marked[reader];
  const who = readerName(session?.readers ?? [], reader);
  const title = key ? `${t("Marked as read - click to undo")} · ${who}` : `${t("Mark as read")} · ${who}`;
  return (
    <button
      type="button"
      className={"read-tick" + (key ? " on" : "") + (full ? " full" : "")}
      aria-pressed={!!key}
      title={title}
      aria-label={full ? undefined : key ? t("Read") : t("Mark as read")}
      onClick={(e) => {
        e.stopPropagation();
        mark.mutate({
          card: loan.card,
          key: loan.key,
          reader,
          isbn: extra.isbn,
          title: loan.title,
          author: loan.author,
          undo: key && key !== "…" ? key : "",
        });
      }}
      disabled={mark.isPending || key === "…"}
    >
      <Icon name="check" size={16} />
      {full ? <span>{t("Read")}</span> : null}
    </button>
  );
}

/** The loan's state like the web app's loan_state: in the bag / stays home / can't renew /
 * read before / renewed n×. */
export function LoanState({ loan, extra, renewing }: { loan: Loan; extra?: LoanExtra; renewing?: boolean }) {
  const { t } = useI18n();
  if (renewing) return <Stamp tone="brand">{t("Renewing")}</Stamp>;
  if (loan.in_bag)
    return (
      <Link to="/visit" search={{ branch: loan.in_bag }} className="state-link" title={t("In the bag")} onClick={(e) => e.stopPropagation()}>
        <Stamp tone="brand" tilt={1}>
          {t("In the bag")}
        </Stamp>
      </Link>
    );
  if (loan.stays_home)
    return (
      <Link to="/visit" search={{ branch: loan.library }} className="state-link" title={t("Stays home")} onClick={(e) => e.stopPropagation()}>
        <Stamp tone="ink">{t("Stays home")}</Stamp>
      </Link>
    );
  if (loan.renewal_blocked) return <Stamp tone="bad">{t("Can't renew")}</Stamp>;
  if (extra?.read_before) return <Stamp tone="ink">{t("Read before")}</Stamp>;
  if (loan.renewals) return <span className="muted small nowrap">{t("renewed {n}×", { n: loan.renewals })}</span>;
  return null;
}

export function Branch({ extra, loan }: { extra?: LoanExtra; loan: Loan }) {
  return (
    <span className="bname" title={loan.library}>
      {extra?.branch_preferred ? <span className="fav">★ </span> : null}
      {extra?.branch_short || loan.library}
    </span>
  );
}

export function LoanTableRow({
  loan,
  extra,
  who,
  renewing,
  flash,
  onOpen,
}: {
  loan: Loan;
  extra?: LoanExtra;
  who?: string;
  renewing: boolean;
  flash: boolean;
  onOpen: (loan: Loan) => void;
}) {
  const i18n = useI18n();
  const tone = dueTone(loan);
  return (
    <li className={"loan-row" + (who ? " with-who" : "") + (flash ? " flash" : "")} id={"loan-" + loan.barcode}>
      <Cover cover={loan.cover} media={loan.media_type} className="cover" />
      <button type="button" className="t" onClick={() => onOpen(loan)}>
        <span className="title">
          <Icon name={MEDIA_ICONS[mediaKind(loan.media_type)]} size={15} className="media" />
          <span>{loan.title}</span>
        </span>
        <span className="sub">{loan.author.length > 1 ? loan.author : loan.media_type}</span>
      </button>
      {who ? <span className="who-tag">{who}</span> : null}
      <span className="where">
        <Icon name="map-pin" size={13} /> <Branch extra={extra} loan={loan} />
      </span>
      <span className="state">
        <LoanState loan={loan} extra={extra} renewing={renewing} />
      </span>
      <span className={"due " + tone}>
        <b>{ddmm(loan.due_date)}</b>
        <small>{dueRel(loan, i18n)}</small>
      </span>
      <span className="act">
        <ReadTick loan={loan} extra={extra} />
      </span>
    </li>
  );
}

export function LoanDeskCard({
  loan,
  extra,
  who,
  renewing,
  flash,
  onOpen,
}: {
  loan: Loan;
  extra?: LoanExtra;
  who?: string;
  renewing: boolean;
  flash: boolean;
  onOpen: (loan: Loan) => void;
}) {
  const i18n = useI18n();
  const tone = dueTone(loan);
  const kind = mediaKind(loan.media_type);
  const name = loan.title.split(" : [")[0].split(" [")[0];
  const state = <LoanState loan={loan} extra={extra} renewing={renewing} />;
  const hasState = renewing || loan.in_bag || loan.stays_home || loan.renewal_blocked || extra?.read_before || loan.renewals;
  return (
    <article className={"lcard" + (tone ? " is-" + tone : "") + (flash ? " flash" : "")} id={"loan-" + loan.barcode}>
      <button type="button" className="lc-cover" onClick={() => onOpen(loan)} aria-label={loan.title}>
        {loan.cover ? (
          <Cover cover={loan.cover} media={loan.media_type} className="lc-img" />
        ) : kind === "console" || kind === "game" ? (
          <span className="lc-jacket game">
            <Icon name="gamepad-2" size={26} />
          </span>
        ) : (
          <span className="jacket" style={{ ["--jacket" as string]: jacketColor(name) }}>
            <b>{name.slice(0, 60)}</b>
            {loan.author.length > 1 ? <span>{loan.author.slice(0, 40)}</span> : null}
          </span>
        )}
        <span className={"lc-due " + tone} title={dueRel(loan, i18n)}>
          {ddmm(loan.due_date)}
        </span>
        <span className="lc-media" title={loan.media_type}>
          <Icon name={MEDIA_ICONS[kind]} size={13} />
        </span>
        {who ? <span className="who-tag">{who}</span> : null}
      </button>
      <div className="lc-body">
        <span className="lc-title" title={loan.title}>
          {name}
        </span>
        <span className="lc-sub">{loan.author.length > 1 ? loan.author : loan.media_type}</span>
        <div className="lc-foot">
          <span className="lc-state">
            {hasState ? (
              state
            ) : (
              <span className="muted small">
                <span className={tone}>{dueRel(loan, i18n)}</span>
                {extra?.branch_short ? " · " + extra.branch_short : ""}
              </span>
            )}
          </span>
          <ReadTick loan={loan} extra={extra} />
        </div>
      </div>
    </article>
  );
}
