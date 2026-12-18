import { useQuery } from "@tanstack/react-query";
import { Outlet, useLocation } from "@tanstack/react-router";
import { useEffect, useMemo, useState } from "react";
import { setCsrf } from "../api/client";
import { sessionQuery } from "../api/queries";
import { queryClient } from "./query";
import { I18nContext, makeI18n, pickLang } from "../i18n";
import { JobsProvider } from "../jobs/JobsProvider";
import { TabBar } from "../ui/TabBar";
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

export function Shell() {
  const session = useQuery(sessionQuery);
  const lang = pickLang(session.data?.language ?? navigator.language);
  const i18n = useMemo(() => makeI18n(lang), [lang]);
  useEffect(() => {
    if (session.data?.csrf_token)
      setCsrf(session.data.csrf_token, async () => (await queryClient.fetchQuery({ ...sessionQuery, staleTime: 0 })).csrf_token);
    document.documentElement.lang = lang;
  }, [session.data?.csrf_token, lang]);
  return (
    <I18nContext.Provider value={i18n}>
      <JobsProvider>
        <div className="shell">
          <main className="main">
            <PageTransition />
          </main>
          <TabBar />
        </div>
      </JobsProvider>
    </I18nContext.Provider>
  );
}
