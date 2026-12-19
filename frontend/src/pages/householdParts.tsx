/** Small pieces the household pages share (icons the app-wide set lacks, avatars, dates). */
import {
  BookCheck, Calendar, IdCard, Globe, Map as MapIcon, Pencil, Phone, ShieldCheck, Star, UserPlus, User,
  type LucideIcon,
} from "lucide-react";
import type { ReactNode } from "react";
import type { I18n } from "../i18n";
import { Icon } from "../ui/Icon";

const EXTRA: Record<string, LucideIcon> = {
  "book-check": BookCheck, calendar: Calendar, "id-card": IdCard, globe: Globe, map: MapIcon,
  pencil: Pencil, phone: Phone, "shield-check": ShieldCheck, star: Star, "user-plus": UserPlus, user: User,
};

/** Icon by lucide name: the app's set plus a few only these pages use. */
export function HIcon({ name, size = 16, className }: { name: string; size?: number; className?: string }) {
  const C = EXTRA[name];
  if (!C) return <Icon name={name} size={size} className={className} />;
  return <C size={size} className={className} aria-hidden="true" />;
}

/** Initial on a coloured disc (tone 0-5: stable per reader, like the web page). */
export function Avatar({ name, tone = 0, big }: { name: string; tone?: number; big?: boolean }) {
  return (
    <span className={`hh-avatar t${tone}` + (big ? " big" : "")} aria-hidden="true">
      {(name || "?").slice(0, 1).toUpperCase()}
    </span>
  );
}

/** "20.12." of a Unix time (Berlin). */
export function ddmm(i18n: I18n, ts: number | null | undefined): string {
  return ts ? i18n.date(new Date(ts * 1000).toISOString()) : "";
}

/** "20.12. 14:05" of a Unix time or ISO string (Berlin). */
export function whenText(i18n: I18n, when: number | string | null | undefined): string {
  if (when === null || when === undefined || when === "") return "";
  const ts = typeof when === "number" ? when : Date.parse(when) / 1000;
  return `${ddmm(i18n, ts)} ${i18n.time(ts)}`;
}

/** A paper card (the web app's deckled sheet) for desktop grids and phone blocks. */
export function Paper({ className = "", children }: { className?: string; children: ReactNode }) {
  return <section className={"hh-paper " + className}>{children}</section>;
}
