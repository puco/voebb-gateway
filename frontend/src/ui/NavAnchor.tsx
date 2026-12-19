import { Link, useRouter } from "@tanstack/react-router";
import type { ReactNode } from "react";
import type { NavItem } from "../app/nav";

/** A link to one of the app's places: inside the app when it has the route, else the web
 * app's page (while that page is not in the app yet). */
export function NavAnchor({
  item,
  className,
  title,
  current,
  onClick,
  children,
}: {
  item: NavItem;
  className?: string;
  title?: string;
  current?: boolean;
  onClick?: () => void;
  children: ReactNode;
}) {
  const router = useRouter();
  const known = item.to in router.routesByPath;
  const props = { className, title, onClick, "aria-current": current ? ("page" as const) : undefined };
  if (!known)
    return (
      <a href={item.classic} {...props}>
        {children}
      </a>
    );
  return (
    <Link to={item.to as "/loans"} preload="intent" {...props}>
      {children}
    </Link>
  );
}

/** Navigate to a place (the palette's Enter). */
export function useGo(): (item: NavItem) => void {
  const router = useRouter();
  return (item) => {
    if (item.to in router.routesByPath) void router.navigate({ to: item.to as "/loans" });
    else window.location.assign(item.classic);
  };
}
