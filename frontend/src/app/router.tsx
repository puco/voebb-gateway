import { createRootRoute, createRoute, createRouter, redirect } from "@tanstack/react-router";
import { LoansPage } from "../pages/Loans";
import { MorePage } from "../pages/More";
import { SearchPage } from "../pages/Search";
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
const loans = createRoute({ getParentRoute: () => root, path: "/loans", component: LoansPage });
const visit = createRoute({
  getParentRoute: () => root,
  path: "/visit",
  component: VisitPage,
  validateSearch: validateVisitSearch,
});
const item = createRoute({ getParentRoute: () => root, path: "/item/$id", component: ItemPage });
const wishlist = createRoute({ getParentRoute: () => root, path: "/wishlist", component: WishlistPage });
const search = createRoute({ getParentRoute: () => root, path: "/search", component: SearchPage });
const more = createRoute({ getParentRoute: () => root, path: "/more", component: MorePage });

export const routeTree = root.addChildren([index, loans, visit, item, wishlist, search, more]);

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
