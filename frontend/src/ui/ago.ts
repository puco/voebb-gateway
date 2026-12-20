import type { I18n } from "../i18n";

/** "just now", "5 minutes ago", "3 hours ago", "2 days ago" of a Unix time. */
export function agoText(ts: number, { t, nt }: Pick<I18n, "t" | "nt">): string {
  const mins = Math.max(0, Math.round((Date.now() / 1000 - ts) / 60));
  if (mins < 2) return t("just now");
  if (mins < 60) return nt("{n} minute ago", "{n} minutes ago", mins);
  const hours = Math.round(mins / 60);
  if (hours < 24) return nt("{n} hour ago", "{n} hours ago", hours);
  return nt("{n} day ago", "{n} days ago", Math.round(hours / 24));
}
