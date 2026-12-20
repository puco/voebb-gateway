import { createRootRoute, createRoute, createRouter, redirect } from "@tanstack/react-router";
import { LoansPage, validateLoansSearch } from "../pages/Loans";
import { RenewPage, validateRenewSearch } from "../pages/Renew";
import { MorePage } from "../pages/More";
import { GamesPage } from "../pages/Games";
import { SearchPage, validateSearchSearch } from "../pages/Search";
import { SeriesPage, validateSeriesSearch } from "../pages/Series";
import { ItemPage } from "../pages/Item";
import { PickupRedirect, validateVisitSearch, VisitPage } from "../pages/Visit";
import { OrderPage, validateOrderSearch } from "../pages/Order";
import { BookPage, validateBookSearch } from "../pages/Book";
import { DiscoverPage, validateDiscoverSearch } from "../pages/Discover";
import { WishlistPage } from "../pages/Wishlist";
import { ReadingPage, validateReadingSearch } from "../pages/Reading";
import { ReadersPage } from "../pages/Readers";
import { CardsPage } from "../pages/Cards";
import { LibrariesPage } from "../pages/Libraries";
import { StatusPage } from "../pages/Status";
import { parseSearch, stringifySearch } from "./search";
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
const reading = createRoute({ getParentRoute: () => root, path: "/reading", component: ReadingPage, validateSearch: validateReadingSearch });
const readers = createRoute({ getParentRoute: () => root, path: "/readers", component: ReadersPage });
const cards = createRoute({ getParentRoute: () => root, path: "/cards", component: CardsPage });
const libraries = createRoute({ getParentRoute: () => root, path: "/libraries", component: LibrariesPage });
const status = createRoute({ getParentRoute: () => root, path: "/status", component: StatusPage });
const pickup = createRoute({ getParentRoute: () => root, path: "/pickup", component: PickupRedirect });
const order = createRoute({ getParentRoute: () => root, path: "/order", component: OrderPage, validateSearch: validateOrderSearch });
const book = createRoute({ getParentRoute: () => root, path: "/book", component: BookPage, validateSearch: validateBookSearch });
const discover = createRoute({ getParentRoute: () => root, path: "/discover", component: DiscoverPage, validateSearch: validateDiscoverSearch });
const more = createRoute({ getParentRoute: () => root, path: "/more", component: MorePage });

export const routeTree = root.addChildren([index, loans, renew, visit, item, wishlist, search, series, games, more, reading, readers, cards, libraries, status, pickup, order, book, discover]);

export const router = createRouter({
  routeTree,
  basepath: "/app",
  defaultPreload: "intent",
  defaultPreloadStaleTime: 0,
  scrollRestoration: true,
  parseSearch,
  stringifySearch,
});

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}
