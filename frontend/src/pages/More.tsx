import { useI18n } from "../i18n";
import { TopBar } from "../ui/Page";

export function MorePage() {
  const { t } = useI18n();
  return <TopBar title={t("More")} />;
}
