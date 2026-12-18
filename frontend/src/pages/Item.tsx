import { useParams } from "@tanstack/react-router";
import { useI18n } from "../i18n";
import { TopBar } from "../ui/Page";

export function ItemPage() {
  const { id } = useParams({ strict: false }) as { id: string };
  const { t } = useI18n();
  return <TopBar title={t("Title")} back sub={id} />;
}
