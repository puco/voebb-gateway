import { useI18n } from "../i18n";
import { TopBar } from "../ui/Page";

export function SearchPage() {
  const { t } = useI18n();
  return <TopBar title={t("Search")} />;
}
