import { useMutation, useQueryClient } from "@tanstack/react-query";
import { post } from "../api/client";
import { useReader } from "../hooks/reader";
import { useI18n } from "../i18n";
import { Icon } from "./Icon";

export type WishTarget = { item_id: string; title?: string; author?: string; series?: string; number?: number | null };

/** ♡ for the "For" reader: on / off their wishlist (no VÖBB request). */
export function WishHeart({ target, wishedBy }: { target: WishTarget; wishedBy: string[] }) {
  const { t } = useI18n();
  const qc = useQueryClient();
  const { reader } = useReader();
  const on = wishedBy.includes(reader);
  const toggle = useMutation({
    mutationFn: (add: boolean) =>
      add
        ? post("/wishlist", { ...target, reader })
        : post("/wishlist/remove", { item_id: target.item_id, reader }),
    onSettled: () => {
      for (const key of ["wishlist", "search", "item", "series", "visit"]) void qc.invalidateQueries({ queryKey: [key] });
    },
  });
  const shown = toggle.isPending ? toggle.variables : on;
  return (
    <button
      type="button"
      className={"icon-btn heart" + (shown ? " on" : "")}
      aria-pressed={shown}
      aria-label={shown ? t("Remove from the wishlist") : t("Add to the wishlist")}
      onClick={(e) => {
        e.preventDefault();
        e.stopPropagation();
        toggle.mutate(!on);
      }}
    >
      <Icon name="heart" size={18} />
    </button>
  );
}
