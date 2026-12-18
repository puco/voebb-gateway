import { useI18n } from "../i18n";
import { TopBar } from "../ui/Page";

export function WishlistPage() {
  const { t } = useI18n();
  return <TopBar title={t("Wishlist")} />;
}
