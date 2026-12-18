import { useRouter } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { useI18n } from "../i18n";
import { Icon } from "./Icon";

/** The top bar of a page: back arrow (sub pages), title with a count, actions on the right. */
export function TopBar({
  title,
  count,
  back,
  icon,
  sub,
  children,
}: {
  title: ReactNode;
  count?: ReactNode;
  back?: boolean;
  icon?: string;
  sub?: ReactNode;
  children?: ReactNode;
}) {
  const router = useRouter();
  const { t } = useI18n();
  return (
    <header className="topbar">
      <div className="topbar-row">
        {back ? (
          <button className="icon-btn" onClick={() => router.history.back()} aria-label={t("Back")}>
            <Icon name="arrow-left" size={20} />
          </button>
        ) : null}
        {icon ? <Icon name={icon} size={20} className="topbar-icon" /> : null}
        <h1 className="topbar-title">
          {title}
          {count !== undefined ? <span className="topbar-count">{count}</span> : null}
        </h1>
        <div className="topbar-actions">{children}</div>
      </div>
      {sub ? <div className="topbar-sub">{sub}</div> : null}
    </header>
  );
}

export function Section({ title, right, tone }: { title: ReactNode; right?: ReactNode; tone?: "bad" | "brand" }) {
  return (
    <div className={"sec" + (tone ? " sec-" + tone : "")}>
      <span className="sec-label">{title}</span>
      {right ? <span className="sec-right">{right}</span> : null}
    </div>
  );
}

export function Stamp({ children, tone = "ink", tilt = -1.2 }: { children: ReactNode; tone?: string; tilt?: number }) {
  return (
    <span className={"stamp stamp-" + tone} style={{ rotate: `${tilt}deg` }}>
      {children}
    </span>
  );
}

export function Chip({
  active,
  onClick,
  children,
  dot,
}: {
  active?: boolean;
  onClick?: () => void;
  children: ReactNode;
  dot?: string;
}) {
  return (
    <button className={"chip" + (active ? " active" : "")} aria-pressed={!!active} onClick={onClick} type="button">
      {dot ? <span className="dot" style={{ background: `var(--${dot})` }} /> : null}
      {children}
    </button>
  );
}

export function Empty({ icon, title, children }: { icon: string; title: ReactNode; children?: ReactNode }) {
  return (
    <div className="empty">
      <Icon name={icon} size={28} />
      <p className="empty-title">{title}</p>
      {children}
    </div>
  );
}

export function Notice({ tone = "info", icon = "info", children }: { tone?: string; icon?: string; children: ReactNode }) {
  return (
    <div className={"notice notice-" + tone} role="status">
      <Icon name={icon} size={15} />
      <div>{children}</div>
    </div>
  );
}

/** Data age: "as of 14:02", "refreshing ..." */
export function Freshness({ asOf, refreshing }: { asOf?: string | null; refreshing?: boolean }) {
  const { t, time } = useI18n();
  if (refreshing) return <span className="fresh refreshing">{t("refreshing ...")}</span>;
  if (!asOf) return null;
  return <span className="fresh">{t("as of {time}", { time: time(Date.parse(asOf) / 1000) })}</span>;
}
