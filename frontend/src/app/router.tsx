import { createRootRoute, createRoute, createRouter, redirect } from "@tanstack/react-router";
import { LoansPage, validateLoansSearch } from "../pages/Loans";
import { RenewPage, validateRenewSearch } from "../pages/Renew";
import { MorePage } from "../pages/More";
import { GamesPage } from "../pages/Games";
import { SearchPage, validateSearchSearch } from "../pages/Search";
import { SeriesPage, validateSeriesSearch } from "../pages/Series";
import { ItemPage } from "../pages/Item";
import { validateVisitSearch, VisitPage } from "../pages/Visit";
import { WishlistPage } from "../pages/Wishlist";
import { Shell } from "./Shell";

const root = createRootRoute({ component: Shell });

const index = createRoute({
  getParentRoute: () => root,
  path: "/",
  beforeLoad: () => {
    throw redirect({ to: "/loans" });
  },
});
const loans = createRoute({ getParentRoute: () => root, path: "/loans", component: LoansPage, validateSearch: validateLoansSearch });
const renew = createRoute({ getParentRoute: () => root, path: "/renew", component: RenewPage, validateSearch: validateRenewSearch });
const visit = createRoute({
  getParentRoute: () => root,
  path: "/visit",
  component: VisitPage,
  validateSearch: validateVisitSearch,
});
const item = createRoute({ getParentRoute: () => root, path: "/item/$id", component: ItemPage });
const wishlist = createRoute({ getParentRoute: () => root, path: "/wishlist", component: WishlistPage });
const search = createRoute({
  getParentRoute: () => root,
  path: "/search",
  component: SearchPage,
  validateSearch: validateSearchSearch,
});
const series = createRoute({
  getParentRoute: () => root,
  path: "/series",
  component: SeriesPage,
  validateSearch: validateSeriesSearch,
});
const games = createRoute({ getParentRoute: () => root, path: "/games", component: GamesPage });
const more = createRoute({ getParentRoute: () => root, path: "/more", component: MorePage });

export const routeTree = root.addChildren([index, loans, renew, visit, item, wishlist, search, series, games, more]);

export const router = createRouter({
  routeTree,
  basepath: "/app",
  defaultPreload: "intent",
  defaultPreloadStaleTime: 0,
  scrollRestoration: true,
});

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}
