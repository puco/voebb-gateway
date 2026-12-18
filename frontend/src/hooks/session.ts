import { useQuery } from "@tanstack/react-query";
import { sessionQuery } from "../api/queries";
import type { Card, Loan } from "../api/types";

export function useSession() {
  return useQuery(sessionQuery).data;
}

export function useCards(): Record<string, Card> {
  const s = useSession();
  return Object.fromEntries((s?.cards ?? []).map((c) => [c.name, c]));
}

export function cardName(cards: Record<string, Card>, name: string): string {
  return cards[name]?.display_name || name;
}

/** Why a swipe-left/renew does nothing for this loan, or undefined when it may work. */
export function renewRefusal(loan: Loan, cards: Record<string, Card>, t: (m: string) => string): string | undefined {
  if (cards[loan.card] && !cards[loan.card].allow_renew) return t("Renewing is off for this card");
  if (loan.renewal_blocked) return loan.note || t("VÖBB won't renew it now");
  return undefined;
}
