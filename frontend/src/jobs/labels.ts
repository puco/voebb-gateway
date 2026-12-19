/** What a job is and what it did, in words (job rows: kind, args, result). */
import type { Job } from "../api/types";
import type { I18n } from "../i18n";

const num = (v: unknown) => (typeof v === "number" ? v : Array.isArray(v) ? v.length : 0);
const str = (v: unknown) => (typeof v === "string" ? v : "");

export function jobTitle(job: Job, { t, nt }: I18n): string {
  const a = job.args ?? {};
  switch (job.kind) {
    case "refresh_loans":
      return t("Refresh loans");
    case "renew": {
      const who = str(a.display_name) || str(a.card);
      if (a.dry_run) return t("Can {who}'s loans be renewed?", { who });
      return typeof a.count === "number"
        ? nt("Renew {n} loan · {who}", "Renew {n} loans · {who}", a.count, { who })
        : t("Renew all · {who}", { who });
    }
    case "check_wishes":
      return a.site || a.branch
        ? t("Check wishes at {site}", { site: str(a.site) || str(a.branch) })
        : t("Check the wishlist");
    case "order":
      return str(a.title) ? t("Order · {title}", { title: str(a.title) }) : t("Order");
    case "scan_games":
      return str(a.short) ? t("Rescan games · {library}", { library: str(a.short) }) : t("Update the games list");
    case "return_check":
      return t("Return check");
    case "canary":
      return t("Check VÖBB pages now");
    case "find_editions":
      return str(a.title) ? t("Look for the book: {title}", { title: str(a.title) }) : t("Look for the book");
    case "check_series":
      return t("Check VÖBB: {series}", { series: str(a.series) });
    default:
      return job.kind;
  }
}

/** One line under the title: progress, waiting, the result or the error. */
export function jobLine(job: Job, i18n: I18n): string {
  const { t, nt } = i18n;
  const r = job.result ?? {};
  if (job.state === "queued") return t("waiting");
  if (job.state === "cancelled") return t("cancelled");
  if (job.state === "failed") return job.error || t("failed");
  if (job.state === "running")
    return job.total > 0 ? t("{done} of {total}", { done: job.done, total: job.total }) : t("running");
  switch (job.kind) {
    case "refresh_loans": {
      const back = num(r.returned);
      const fresh = num(r.new);
      const parts = [];
      if (back) parts.push(nt("{n} returned", "{n} returned", back));
      if (fresh) parts.push(nt("{n} new", "{n} new", fresh));
      return parts.join(" · ") || t("no changes");
    }
    case "order":
    case "scan_games":
      return str(r.text) || t("done");
    case "renew": {
      if (str(r.text)) return str(r.text);
      const results = Array.isArray(r.results) ? (r.results as { success?: boolean }[]) : [];
      if (r.dry_run) {
        const ok = results.filter((x) => x.success).length;
        return nt("{n} can be renewed", "{n} can be renewed", ok);
      }
      const renewed = num(r.renewed);
      const refused = results.length - renewed;
      return [
        nt("{n} renewed", "{n} renewed", renewed),
        refused > 0 ? nt("{n} refused", "{n} refused", refused) : "",
      ]
        .filter(Boolean)
        .join(" · ");
    }
    case "canary":
      return r.ok ? t("Daily check passed.") : r.skipped ? `${t("skipped")} (${str(r.error)})` : str(r.error) || t("done");
    case "check_wishes":
      return num(r.new) ? nt("{n} new on the shelf", "{n} new on the shelf", num(r.new)) : t("nothing new");
    case "find_editions":
      return num(r.printed)
        ? nt("{n} printed edition found.", "{n} printed editions found.", num(r.printed))
        : t("No printed edition at VÖBB.");
    case "check_series":
      return nt("{n} volume checked", "{n} volumes checked", num(r.checked));
    default:
      return t("done");
  }
}
