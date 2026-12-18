import { useI18n } from "../i18n";
import { JobFab, ResultPill } from "./JobFab";
import { jobLine, jobTitle } from "./labels";
import type { FabItem } from "./model";
import type { StreamStatus } from "./stream";

/** Bottom right, above the tab bar: one small round button per job (design: Loans · Jobs
 * running). Tap: the jobs sheet. */
export function JobDock({
  items,
  status,
  onOpen,
}: {
  items: FabItem[];
  status: StreamStatus;
  onOpen: (id?: string) => void;
}) {
  const i18n = useI18n();
  const { t } = i18n;
  if (!items.length) return null;
  return (
    <div className="dock" role="region" aria-label={t("Jobs")} data-status={status}>
      {items.map((item) =>
        item.state === "result" && item.job ? (
          <ResultPill key={item.id} label={jobLine(item.job, i18n)} onClick={() => onOpen(item.id)} />
        ) : (
          <JobFab
            key={item.id}
            item={item}
            label={
              item.job
                ? `${jobTitle(item.job, i18n)}: ${jobLine(item.job, i18n)}`
                : t("Waiting for the connection")
            }
            onClick={() => onOpen(item.id)}
          />
        ),
      )}
    </div>
  );
}
