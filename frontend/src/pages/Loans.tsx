import { useI18n } from "../i18n";
import { TopBar } from "../ui/Page";

export function LoansPage() {
  const { t } = useI18n();
  return <TopBar title={t("Loans")} />;
}
