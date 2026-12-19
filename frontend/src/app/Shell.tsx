import { useQuery } from "@tanstack/react-query";
import { Outlet, useLocation } from "@tanstack/react-router";
import { useCallback, useEffect, useMemo, useState } from "react";
import { setCsrf } from "../api/client";
import { sessionQuery } from "../api/queries";
import { queryClient } from "./query";
import { I18nContext, makeI18n, pickLang } from "../i18n";
import { JobsProvider } from "../jobs/JobsProvider";
import { useDesktop } from "../hooks/desktop";
import { useOnline } from "../hooks/online";
import { TabBar } from "../ui/TabBar";
import { Rail } from "../ui/Rail";
import { Palette, usePaletteKeys } from "../ui/Palette";
import "../ui/shellIcons";
import "../styles/shell.css";
import { directionFor, type Direction } from "./nav";

/** Re-keys the page on every path change and plays the enter animation for its direction
 * (cached data renders at once, so the new page is complete while it slides in). */
function PageTransition() {
  const { pathname } = useLocation();
  const [state, setState] = useState<{ path: string; dir: Direction }>({ path: pathname, dir: "fade" });
  if (state.path !== pathname) setState({ path: pathname, dir: directionFor(state.path, pathname) });
  return (
    <div key={pathname} className={"page page-" + state.dir}>
      <Outlet />
    </div>
  );
}

const RAIL_KEY = "rail"; // shared with the web app (static/app.js): "min" = collapsed

/** The collapsed rail, remembered per device (html.rail-min, set before paint in index.html). */
function useRailMin(): [boolean, () => void] {
  const [min, setMin] = useState(() => localStorage.getItem(RAIL_KEY) === "min");
  useEffect(() => {
    document.documentElement.classList.toggle("rail-min", min);
  }, [min]);
  const toggle = useCallback(() => {
    setMin((m) => {
      localStorage.setItem(RAIL_KEY, m ? "" : "min");
      return !m;
    });
  }, []);
  return [min, toggle];
}

/** Phones: pages + the tab bar. Desktop (>= 1024 px): the rail on the left, pages in a
 * column of at most 1180 px. Both: the "/" palette and the job dock. */
export function Shell() {
  const session = useQuery(sessionQuery);
  const lang = pickLang(session.data?.language ?? navigator.language);
  const i18n = useMemo(() => makeI18n(lang), [lang]);
  const desktop = useDesktop();
  const online = useOnline();
  const [railMin, toggleRail] = useRailMin();
  const [palette, setPalette] = useState(false);
  const openPalette = useCallback(() => setPalette(true), []);
  usePaletteKeys(openPalette);
  useEffect(() => {
    if (session.data?.csrf_token)
      setCsrf(session.data.csrf_token, async () => (await queryClient.fetchQuery({ ...sessionQuery, staleTime: 0 })).csrf_token);
    document.documentElement.lang = lang;
  }, [session.data?.csrf_token, lang]);
  return (
    <I18nContext.Provider value={i18n}>
      <JobsProvider>
        <div className="shell">
          {desktop ? <Rail min={railMin} onToggle={toggleRail} onSearch={openPalette} /> : null}
          <main className="main" id="main">
            {online ? null : (
              <div className="offline-banner" role="status">
                {i18n.t("No connection - showing what was loaded before.")}
              </div>
            )}
            <PageTransition />
          </main>
          {desktop ? null : <TabBar />}
        </div>
        <Palette open={palette} onClose={() => setPalette(false)} />
      </JobsProvider>
    </I18nContext.Provider>
  );
}
