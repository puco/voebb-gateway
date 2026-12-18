/** Translations like the web app's (gateway/i18n.py): catalogs keyed by the English text,
 * a missing entry falls back to English. The SPA's own texts live in ./de.json, ./sk.json;
 * texts it shares with the web app come from src/gateway/locales. i18n.test.ts checks that
 * every t()/nt() text has a German and a Slovak entry. */
import { createContext, useContext } from "react";
import sharedDe from "../../../src/gateway/locales/de.json";
import sharedSk from "../../../src/gateway/locales/sk.json";
import appDe from "./de.json";
import appSk from "./sk.json";

export type Lang = "en" | "de" | "sk";
type Catalog = Record<string, string | string[]>;

export const CATALOGS: Record<Lang, Catalog> = {
  en: {},
  de: { ...(sharedDe as Catalog), ...(appDe as Catalog) },
  sk: { ...(sharedSk as Catalog), ...(appSk as Catalog) },
};

export function pluralIndex(lang: Lang, n: number): number {
  if (lang === "sk") return n === 1 ? 0 : n >= 2 && n <= 4 ? 1 : 2;
  return n === 1 ? 0 : 1;
}

function format(text: string, values?: Record<string, unknown>): string {
  if (!values) return text;
  return text.replace(/\{(\w+)\}/g, (m, k: string) => (k in values ? String(values[k]) : m));
}

export function translate(lang: Lang, message: string, values?: Record<string, unknown>): string {
  const found = CATALOGS[lang][message];
  return format(typeof found === "string" && found ? found : message, values);
}

export function translatePlural(
  lang: Lang,
  singular: string,
  plural: string,
  n: number,
  values?: Record<string, unknown>,
): string {
  const forms = CATALOGS[lang][singular];
  const text = Array.isArray(forms) && forms.length
    ? forms[Math.min(pluralIndex(lang, n), forms.length - 1)]
    : n === 1 ? singular : plural;
  return format(text, { n, ...values });
}

export function pickLang(value: string | undefined): Lang {
  const v = (value ?? "").toLowerCase().split("-")[0];
  if (v === "de" || v === "sk") return v;
  if (v === "cs") return "sk";
  return "en";
}

export type I18n = {
  lang: Lang;
  t: (message: string, values?: Record<string, unknown>) => string;
  nt: (singular: string, plural: string, n: number, values?: Record<string, unknown>) => string;
  date: (iso: string | null | undefined, opts?: Intl.DateTimeFormatOptions) => string;
  time: (unixSeconds: number | null | undefined) => string;
};

export function makeI18n(lang: Lang): I18n {
  const locale = lang === "en" ? "en-GB" : lang;
  return {
    lang,
    t: (m, v) => translate(lang, m, v),
    nt: (s, p, n, v) => translatePlural(lang, s, p, n, v),
    date: (iso, opts = { day: "2-digit", month: "2-digit" }) => {
      if (!iso) return "";
      const d = new Date(iso.length === 10 ? iso + "T12:00:00" : iso);
      return new Intl.DateTimeFormat(locale, { timeZone: "Europe/Berlin", ...opts }).format(d);
    },
    time: (ts) =>
      ts
        ? new Intl.DateTimeFormat(locale, { hour: "2-digit", minute: "2-digit", timeZone: "Europe/Berlin" }).format(
            new Date(ts * 1000),
          )
        : "",
  };
}

export const I18nContext = createContext<I18n>(makeI18n("en"));
export const useI18n = () => useContext(I18nContext);
