/** The desktop sidebar (>= 1024 px), like the web app's rail (base.html): brand and collapse
 * button, the "/" search, the places in three groups, and the footer - connection, dark
 * mode, language, today's VÖBB requests + build (-> Status) and the login with log out. */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useLocation } from "@tanstack/react-router";
import { shellQuery, useSetLanguage } from "../api/loans";
import { NAV_FIND, NAV_HOME, NAV_MORE, NAV_TODAY, isOn, type NavItem } from "../app/nav";
import { persister } from "../app/query";
import { systemDark, toggledTheme, useTheme } from "../app/theme";
import { useOnline } from "../hooks/online";
import { useSession } from "../hooks/session";
import { useI18n } from "../i18n";
import { Icon } from "./Icon";
import { NavAnchor } from "./NavAnchor";

const STATUS = NAV_MORE.find((n) => n.to === "/status")!;

export function Rail({ min, onToggle, onSearch }: { min: boolean; onToggle: () => void; onSearch: () => void }) {
  const { t } = useI18n();
  const { pathname } = useLocation();
  const group = (items: NavItem[]) =>
    items.map((item) => (
      <NavAnchor
        key={item.to}
        item={item}
        className={isOn(item.to, pathname) ? "on" : undefined}
        current={pathname === item.to}
        title={t(item.label)}
      >
        <Icon name={item.icon} size={19} />
        <span>{t(item.label)}</span>
      </NavAnchor>
    ));
  return (
    <aside className="rail" aria-label={t("Main")}>
      <div className="rail-brand">
        <img src="/web/static/icon.svg" alt="" />
        <span className="name">
          <b>VÖBB</b>
          <small>{t("Household library")}</small>
        </span>
        <button
          type="button"
          className="ctl-btn collapse-btn"
          onClick={onToggle}
          title={t("Collapse menu")}
          aria-label={t("Collapse menu")}
          aria-expanded={!min}
        >
          <Icon name={min ? "panel-left-open" : "panel-left-close"} size={16} />
        </button>
      </div>
      <button type="button" className="rail-search" onClick={onSearch} title={`${t("Search")} (/)`}>
        <Icon name="search" size={16} />
        <span className="label">{t("Search")}</span>
        <kbd>/</kbd>
      </button>
      <nav>
        {group(NAV_TODAY)}
        <div className="group">{t("Find")}</div>
        {group(NAV_FIND)}
        <div className="group">{t("Household")}</div>
        {group(NAV_HOME)}
      </nav>
      <RailFoot />
    </aside>
  );
}

function RailFoot() {
  const { t } = useI18n();
  const online = useOnline();
  const shell = useQuery(shellQuery).data;
  const traffic = shell?.traffic;
  const dot = !traffic ? "" : traffic.circuit_open ? "bad" : traffic.remaining < traffic.budget * 0.15 ? "warn" : "ok";
  return (
    <div className="rail-foot">
      <div className="rail-ctl">
        <span className={"ctl-btn net" + (online ? "" : " off")} title={t("Connection")} role="img" aria-label={t("Connection")}>
          <Icon name={online ? "wifi" : "wifi-off"} size={16} />
        </span>
        <ThemeButton />
        <Langs />
      </div>
      <NavAnchor item={STATUS} className="rail-status" title={t("Status")}>
        <span className={"dot " + dot} />
        <span>
          {traffic ? t("{used} of {budget} requests", { used: traffic.used, budget: traffic.budget }) : "…"}
          {shell ? " · " + (shell.build.short || shell.build.label) : ""}
        </span>
      </NavAnchor>
      <UserBox className="rail-user" />
    </div>
  );
}

export function ThemeButton() {
  const { t } = useI18n();
  const [theme, setTheme] = useTheme();
  const dark = theme === "dark" || (theme === "system" && systemDark());
  return (
    <button
      type="button"
      className="ctl-btn theme-btn"
      onClick={() => setTheme(toggledTheme(theme, systemDark()))}
      title={t("Dark mode")}
      aria-label={t("Dark mode")}
      aria-pressed={dark}
    >
      <Icon name={dark ? "sun" : "moon"} size={16} />
    </button>
  );
}

/** EN DE SK - the same choice as the web app's /web/lang/{code} (one cookie). */
export function Langs() {
  const { t, lang } = useI18n();
  const session = useSession();
  const setLanguage = useSetLanguage();
  const languages = session?.languages ?? { en: "English", de: "Deutsch", sk: "Slovenčina" };
  return (
    <span className="langs" title={t("Language")} role="group" aria-label={t("Language")}>
      {Object.entries(languages).map(([code, label]) => (
        <button
          key={code}
          type="button"
          lang={code}
          title={label}
          className={code === lang ? "current" : undefined}
          aria-pressed={code === lang}
          disabled={setLanguage.isPending}
          onClick={() => code !== lang && setLanguage.mutate(code)}
        >
          {code.toUpperCase()}
        </button>
      ))}
    </span>
  );
}

/** The login and log out (a form post to /web/logout: the web app's session ends; the app's
 * saved data and offline copies are removed first). */
export function UserBox({ className }: { className: string }) {
  const { t } = useI18n();
  const session = useSession();
  const qc = useQueryClient();
  if (!session) return null;
  const user = session.user;
  const logout = async (form: HTMLFormElement) => {
    qc.clear();
    await persister.removeClient();
    localStorage.removeItem("voebb-bag-queue");
    if ("caches" in window)
      for (const key of await caches.keys()) if (key.startsWith("voebb-app-")) await caches.delete(key);
    form.submit();
  };
  return (
    <div className={className}>
      <span className="avatar" aria-hidden="true">
        {(user.name || "?").slice(0, 1).toUpperCase()}
      </span>
      <span className="name">
        <b>{user.name}</b>
        <small>{t("Household")}</small>
      </span>
      {!user.anonymous ? (
        <form
          method="post"
          action="/web/logout"
          onSubmit={(e) => {
            e.preventDefault();
            void logout(e.currentTarget);
          }}
        >
          <input type="hidden" name="csrf" value={session.csrf_token} />
          <button className="ctl-btn" title={t("Log out")} aria-label={t("Log out")}>
            <Icon name="log-out" size={16} />
          </button>
        </form>
      ) : null}
    </div>
  );
}
