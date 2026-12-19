import { useQuery } from "@tanstack/react-query";
import { useLocation } from "@tanstack/react-router";
import { shellQuery } from "../api/loans";
import { NAV_FIND, NAV_HOME, NAV_MORE, TABS, type NavItem } from "../app/nav";
import { useTheme } from "../app/theme";
import { useSession } from "../hooks/session";
import { useI18n } from "../i18n";
import { Icon } from "../ui/Icon";
import { NavAnchor } from "../ui/NavAnchor";
import { Chip, Section, TopBar } from "../ui/Page";
import { Langs, UserBox } from "../ui/Rail";
import { ReaderPicker } from "../ui/ReaderPicker";
import { useRouter } from "@tanstack/react-router";

const SUBS: Record<string, string> = {
  "/series": "The series you follow",
  "/games": "Games index and watch list",
};

/** Phones: every place the tab bar has no room for (the web app's More sheet), the look,
 * the language, today's VÖBB requests and the login. */
export function MorePage() {
  const { t } = useI18n();
  const session = useSession();
  const [theme, setTheme] = useTheme();
  const shell = useQuery(shellQuery).data;
  const tabs = new Set<string>(TABS);
  const find = [...NAV_FIND, ...NAV_MORE.filter((n) => n.to === "/series" || n.to === "/pickup")].filter((n) => !tabs.has(n.to));
  const home = [...NAV_HOME, ...NAV_MORE.filter((n) => n.to === "/renew" || n.to === "/status")];
  return (
    <>
      <TopBar title={t("More")} />
      <ReaderPicker />
      <Section title={t("Find")} />
      <ul className="sheet-list">
        {find.map((item) => (
          <NavRow key={item.to} item={item} sub={SUBS[item.to]} />
        ))}
      </ul>
      <Section title={t("Household")} />
      <ul className="sheet-list">
        {home.map((item) => (
          <NavRow key={item.to} item={item} />
        ))}
      </ul>
      <Section title={t("Cards")} />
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
          <Chip key={th} active={theme === th} onClick={() => setTheme(th)}>
            <Icon name={th === "dark" ? "moon" : th === "light" ? "sun" : "settings"} size={14} />{" "}
            {th === "system" ? t("System") : th === "light" ? t("Light") : t("Dark")}
          </Chip>
        ))}
      </div>
      <Section title={t("Language")} />
      <div className="more-ctl">
        <Langs />
        {shell ? (
          <span className="muted small">
            {t("{used} of {budget} requests", { used: shell.traffic.used, budget: shell.traffic.budget })} ·{" "}
            {shell.build.short || shell.build.label}
          </span>
        ) : null}
      </div>
      <UserBox className="more-user" />
    </>
  );
}

function NavRow({ item, sub }: { item: NavItem; sub?: string }) {
  const { t } = useI18n();
  const router = useRouter();
  const { pathname } = useLocation();
  const inApp = item.to in router.routesByPath;
  return (
    <li>
      <NavAnchor item={item} className="row site-row" current={pathname === item.to}>
        <Icon name={item.icon} size={20} className="row-icon" />
        <span className="row-text">
          <span className="row-title">{t(item.label)}</span>
          {sub ? <span className="row-sub">{t(sub)}</span> : !inApp ? <span className="row-sub">{t("classic page")}</span> : null}
        </span>
        <Icon name={inApp ? "chevron-right" : "external-link"} size={inApp ? 18 : 16} className="muted" />
      </NavAnchor>
    </li>
  );
}
