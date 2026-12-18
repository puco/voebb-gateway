import { Link } from "@tanstack/react-router";
import { useI18n } from "../i18n";
import { Icon } from "./Icon";

const TABS = [
  { to: "/loans", icon: "book-open", label: "Loans" },
  { to: "/visit", icon: "map-pin", label: "Visit" },
  { to: "/wishlist", icon: "heart", label: "Wishlist" },
  { to: "/search", icon: "search", label: "Search" },
  { to: "/more", icon: "menu", label: "More" },
] as const;

export function TabBar({ badges = {} }: { badges?: Record<string, number> }) {
  const { t } = useI18n();
  const labels: Record<string, string> = {
    Loans: t("Loans"),
    Visit: t("Visit"),
    Wishlist: t("Wishlist"),
    Search: t("Search"),
    More: t("More"),
  };
  return (
    <nav className="tabbar" aria-label={t("Main")}>
      {TABS.map((tab) => (
        <Link
          key={tab.to}
          to={tab.to}
          className="tab"
          activeProps={{ className: "tab active", "aria-current": "page" }}
          activeOptions={{ includeSearch: false }}
          preload="intent"
        >
          <span className="tab-pill">
            <Icon name={tab.icon} size={22} strokeWidth={1.8} />
            {badges[tab.to] ? <span className="tab-badge">{badges[tab.to]}</span> : null}
          </span>
          <span className="tab-label">{labels[tab.label]}</span>
        </Link>
      ))}
    </nav>
  );
}
