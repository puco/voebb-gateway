/** Event-stream cache keys -> the app's query keys (docs/SPA_API.md "Event stream"). */
import type { QueryKey } from "@tanstack/react-query";
import type { Job } from "../api/types";

export function queriesFor(keys: string[]): QueryKey[] {
  const out = new Map<string, QueryKey>();
  const add = (k: QueryKey) => out.set(JSON.stringify(k), k);
  for (const key of keys) {
    const [kind, rest = ""] = key.split(/:(.*)/s);
    switch (kind) {
      case "account":
      case "reservations":
        add(["loans"]);
        add(["visit"]);
        add(["cards"]);
        break;
      case "wishlist":
        add(["wishlist"]);
        add(["visit"]);
        break;
      case "item":
        add(["item", rest]);
        add(["visit"]);
        add(["wishlist"]);
        add(["series"]);
        break;
      case "search":
        add(["search"]);
        break;
      case "games":
        add(["games"]);
        break;
      default:
        add([kind]);
    }
  }
  return [...out.values()];
}

/** What to refetch when a job finishes (its invalidate events may have been missed). */
export function queriesAfter(job: Job): QueryKey[] {
  switch (job.kind) {
    case "refresh_loans":
      return [["loans"], ["visit"], ["cards"], ["reading"]];
    case "renew":
      return [["loans"], ["visit"]];
    case "canary":
      return [["status"]];
    case "check_wishes":
      return [["visit"], ["wishlist"]];
    case "scan_games":
      return [["games"]];
    case "order":
      return [["order"], ["visit"], ["wishlist"], ["cards"], ["loans"]];
    default:
      return [["loans"], ["visit"], ["wishlist"]];
  }
}
