import { Link } from "@tanstack/react-router";
import { useState } from "react";
import { applyTheme, storedTheme, type Theme } from "../app/theme";
import { useSession } from "../hooks/session";
import { useI18n } from "../i18n";
import { Icon } from "../ui/Icon";
import { Chip, Section, TopBar } from "../ui/Page";
import { ReaderPicker } from "../ui/ReaderPicker";

export function MorePage() {
  const { t, lang } = useI18n();
  const session = useSession();
  const [theme, setTheme] = useState<Theme>(storedTheme());
  const pick = (next: Theme) => {
    applyTheme(next);
    setTheme(next);
  };
  return (
    <>
      <TopBar title={t("More")} />
      <ReaderPicker />
      <ul className="sheet-list">
        <NavRow to="/series" icon="list-ordered" label={t("Series")} sub={t("The series you follow")} />
        {session?.features.games ? <NavRow to="/games" icon="gamepad-2" label={t("Games")} sub={t("Games index and watch list")} /> : null}
        <ClassicRow href="/web/libraries" icon="building-2" label={t("Libraries")} />
        <ClassicRow href="/web/readers" icon="users" label={t("Readers")} />
        <ClassicRow href="/web/status" icon="activity" label={t("Status")} />
      </ul>
      <Section title={t("Household")} />
      <ul className="sheet-list">
        {session?.cards.map((c) => (
          <li className="row" key={c.name}>
            <Icon name="ticket" size={18} className="row-icon" />
            <span className="row-text">
              <span className="row-title">{c.display_name}</span>
              <span className="row-sub">
                {c.allow_renew ? <span>{t("renews")}</span> : <span className="muted">{t("no renewing")}</span>}
                {c.allow_order ? <span>{t("orders")}</span> : null}
                {c.preferred_branches.length ? <span className="muted">{c.preferred_branches.length} ♥</span> : null}
              </span>
            </span>
          </li>
        ))}
      </ul>
      <Section title={t("Look")} />
      <div className="chips">
        {(["system", "light", "dark"] as const).map((th) => (
          <Chip key={th} active={theme === th} onClick={() => pick(th)}>
            <Icon name={th === "dark" ? "moon" : th === "light" ? "sun" : "settings"} size={14} />{" "}
            {th === "system" ? t("System") : th === "light" ? t("Light") : t("Dark")}
          </Chip>
        ))}
      </div>
      <Section title={t("Language")} />
      <div className="chips">
        {Object.entries(session?.languages ?? {}).map(([code, name]) => (
          <a key={code} className={"chip" + (code === lang ? " active" : "")} href={`/web/lang/${code}?next=/app/more`}>
            {name}
          </a>
        ))}
      </div>
      <p className="muted small pad">
        {session?.user.name} · {session?.version}
      </p>
    </>
  );
}

function NavRow({ to, icon, label, sub }: { to: "/series" | "/games"; icon: string; label: string; sub: string }) {
  return (
    <li>
      <Link to={to} className="row site-row">
        <Icon name={icon} size={20} className="row-icon" />
        <span className="row-text">
          <span className="row-title">{label}</span>
          <span className="row-sub">{sub}</span>
        </span>
        <Icon name="chevron-right" size={18} className="muted" />
      </Link>
    </li>
  );
}

/** Pages the app does not have yet: the classic web app opens. */
function ClassicRow({ href, icon, label }: { href: string; icon: string; label: string }) {
  const { t } = useI18n();
  return (
    <li>
      <a href={href} className="row site-row">
        <Icon name={icon} size={20} className="row-icon" />
        <span className="row-text">
          <span className="row-title">{label}</span>
          <span className="row-sub">{t("classic page")}</span>
        </span>
        <Icon name="external-link" size={16} className="muted" />
      </a>
    </li>
  );
}
