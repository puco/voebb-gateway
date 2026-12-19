/** Loan rows, cards and the per-loan sheet, shared by Loans and Visit. */
import { useMutation } from "@tanstack/react-query";
import type { Card, Loan } from "../api/types";
import type { BagVars, KeepVars } from "../api/mutations";
import { renewRefusal } from "../hooks/session";
import { useI18n, type I18n } from "../i18n";
import { Cover } from "../ui/Cover";
import { Icon } from "../ui/Icon";
import { Stamp } from "../ui/Page";
import { Sheet } from "../ui/Sheet";
import { SwipeRow, type SwipeAction } from "../ui/SwipeRow";

export function dueText(loan: Loan, { t, nt, date }: I18n): { text: string; tone: string } {
  if (loan.days_left === null || loan.due_date === null) return { text: "", tone: "" };
  if (loan.days_left < 0) return { text: nt("{n} day overdue", "{n} days overdue", -loan.days_left), tone: "bad" };
  if (loan.days_left === 0) return { text: t("due today"), tone: "bad" };
  if (loan.days_left <= 3) return { text: t("due {date}", { date: date(loan.due_date) }), tone: "warn" };
  return { text: t("due {date}", { date: date(loan.due_date) }), tone: "" };
}

export function LoanStamps({ loan, renewing }: { loan: Loan; renewing?: boolean }) {
  const { t } = useI18n();
  if (renewing) return <Stamp tone="brand">{t("Renewing")}</Stamp>;
  if (loan.in_bag) return <Stamp tone="brand" tilt={1}>{t("In the bag")}</Stamp>;
  if (loan.stays_home) return <Stamp tone="ink">{t("Stays home")}</Stamp>;
  if (loan.renewal_blocked) return <Stamp tone="bad">{t("Can't renew")}</Stamp>;
  return null;
}

/** The two swipe directions for a loan: right = into the bag for its library (left again =
 * out), left = renew (batched) or the reason it can't. */
export function useLoanSwipes(
  loan: Loan,
  cards: Record<string, Card>,
  renewAdd: (loan: Loan) => void,
  branch?: string,
): { right?: SwipeAction; left?: SwipeAction } {
  const { t, date } = useI18n();
  const bag = useMutation<unknown, Error, BagVars>({ mutationKey: ["bag"] });
  const where = branch ?? loan.library;
  const inBag = !!loan.in_bag;
  const refusal = renewRefusal(loan, cards, t);
  const right: SwipeAction | undefined = inBag
    ? undefined
    : loan.stays_home
      ? undefined
      : {
          label: t("Into the bag"),
          sub: t("let go to drop"),
          icon: "shopping-bag",
          tone: "brand",
          onCommit: () => bag.mutate({ branch: where, key: loan.key, put: "in" }),
        };
  const left: SwipeAction = inBag
    ? {
        label: t("Out of the bag"),
        icon: "undo-2",
        tone: "line",
        onCommit: () => bag.mutate({ branch: where, key: loan.key, put: "out" }),
      }
    : {
        label: refusal ? t("Can't renew") : t("Renew"),
        sub: loan.due_date ? t("due {date}", { date: date(loan.due_date) }) : undefined,
        icon: "calendar-clock",
        tone: "mark",
        refused: refusal,
        onCommit: () => renewAdd(loan),
      };
  return { right, left };
}

export function LoanRow({
  loan,
  cards,
  renewAdd,
  renewing,
  flash,
  branch,
  onOpen,
  showCard = true,
  extra,
}: {
  loan: Loan;
  cards: Record<string, Card>;
  renewAdd: (loan: Loan) => void;
  renewing: boolean;
  flash?: boolean;
  branch?: string;
  onOpen: (loan: Loan) => void;
  showCard?: boolean;
  extra?: React.ReactNode;
}) {
  const i18n = useI18n();
  const { t } = i18n;
  const swipes = useLoanSwipes(loan, cards, renewAdd, branch);
  const bag = useMutation<unknown, Error, BagVars>({ mutationKey: ["bag"] });
  const due = dueText(loan, i18n);
  const who = cards[loan.card]?.display_name ?? loan.card;
  return (
    <SwipeRow right={swipes.right} left={swipes.left} className={flash ? "flash" : ""}>
      <div className={"row" + (flash ? " flash" : "")}>
        <button type="button" className="row-main" onClick={() => onOpen(loan)}>
          <Cover cover={loan.cover} media={loan.media_type} />
          <span className="row-text">
            <span className="row-title">{loan.title}</span>
            <span className="row-sub">
              {showCard ? <span>{who}</span> : null}
              {due.text ? <span className={due.tone}>{due.text}</span> : null}
              <LoanStamps loan={loan} renewing={renewing} />
              {extra}
            </span>
          </span>
        </button>
        <button
          type="button"
          className={"tick" + (loan.in_bag ? " on" : "")}
          aria-pressed={!!loan.in_bag}
          aria-label={loan.in_bag ? t("Take out of the bag") : t("Put into the bag")}
          disabled={loan.stays_home}
          onClick={() => bag.mutate({ branch: branch ?? loan.library, key: loan.key, put: loan.in_bag ? "out" : "in" })}
        >
          <Icon name="check" size={17} strokeWidth={2.6} />
        </button>
      </div>
    </SwipeRow>
  );
}

export function LoanCard({ loan, cards, renewing, flash, onOpen }: {
  loan: Loan;
  cards: Record<string, Card>;
  renewing: boolean;
  flash?: boolean;
  onOpen: (loan: Loan) => void;
}) {
  const i18n = useI18n();
  const due = dueText(loan, i18n);
  const who = cards[loan.card]?.display_name ?? loan.card;
  return (
    <button type="button" className={"loan-card" + (flash ? " flash" : "")} onClick={() => onOpen(loan)}>
      <span className="loan-cover">
        <Cover cover={loan.cover} media={loan.media_type} className="loan-img" />
        {loan.due_date ? (
          <span className={"due-chip " + (loan.due_group === "overdue" ? "bad" : loan.due_group === "week" ? "warn" : "")}>
            {i18n.date(loan.due_date)}
          </span>
        ) : null}
      </span>
      <span className="loan-body">
        <span className="loan-title">{loan.title}</span>
        <span className={"loan-sub " + due.tone}>
          {who}
          {loan.due_group === "overdue" ? " · " + i18n.t("overdue") : ""}
        </span>
        <LoanStamps loan={loan} renewing={renewing} />
      </span>
    </button>
  );
}

/** Everything about one loan, with the same actions as the swipes (and more). */
export function LoanSheet({
  loan,
  cards,
  onClose,
  renewAdd,
  branch,
  children,
}: {
  loan: Loan | null;
  cards: Record<string, Card>;
  onClose: () => void;
  renewAdd: (loan: Loan) => void;
  branch?: string;
  /** More for this loan (Loans: the ✓ Read toggle) */
  children?: React.ReactNode;
}) {
  const i18n = useI18n();
  const { t } = i18n;
  const bag = useMutation<unknown, Error, BagVars>({ mutationKey: ["bag"] });
  const keep = useMutation<unknown, Error, KeepVars>({ mutationKey: ["keep"] });
  const l = loan;
  const refusal = l ? renewRefusal(l, cards, t) : undefined;
  const where = l ? (branch ?? l.library) : "";
  return (
    <Sheet open={!!l} onClose={onClose} label={l?.title} title={l ? <h2>{l.title}</h2> : null}>
      {l ? (
        <div className="loan-detail">
          <div className="loan-detail-head">
            <Cover cover={l.cover} media={l.media_type} className="cover big" />
            <dl>
              {l.author ? (
                <>
                  <dt>{t("Author")}</dt>
                  <dd>{l.author}</dd>
                </>
              ) : null}
              <dt>{t("Card")}</dt>
              <dd>{cards[l.card]?.display_name ?? l.card}</dd>
              <dt>{t("Due")}</dt>
              <dd className={dueText(l, i18n).tone}>{l.due_date ? i18n.date(l.due_date, { day: "2-digit", month: "2-digit", year: "numeric" }) : "–"}</dd>
              <dt>{t("Library")}</dt>
              <dd>{l.library}</dd>
              {l.shelf_mark ? (
                <>
                  <dt>{t("Shelf mark")}</dt>
                  <dd><span className="sig">{l.shelf_mark}</span></dd>
                </>
              ) : null}
              <dt>{t("Renewals")}</dt>
              <dd>{l.renewals}</dd>
            </dl>
          </div>
          {l.note ? <p className="muted small pad">{l.note}</p> : null}
          <div className="sheet-actions">
            <button
              className="btn primary"
              disabled={!!refusal}
              title={refusal}
              onClick={() => {
                renewAdd(l);
                onClose();
              }}
            >
              <Icon name="calendar-clock" size={16} /> {t("Renew")}
            </button>
            {!l.stays_home ? (
              <button
                className="btn"
                onClick={() => {
                  bag.mutate({ branch: where, key: l.key, put: l.in_bag ? "out" : "in" });
                  onClose();
                }}
              >
                <Icon name="shopping-bag" size={16} /> {l.in_bag ? t("Take out of the bag") : t("Put into the bag")}
              </button>
            ) : null}
            <button
              className="btn"
              onClick={() => {
                keep.mutate({ branch: where, key: l.key, put: l.stays_home ? "out" : "in" });
                onClose();
              }}
            >
              <Icon name="house" size={16} /> {l.stays_home ? t("Bring it back after all") : t("It stays home")}
            </button>
          </div>
          {refusal ? <p className="muted small pad">{refusal}</p> : null}
          {children}
        </div>
      ) : null}
    </Sheet>
  );
}
