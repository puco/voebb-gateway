/** The "/" palette (like the web app's): search the catalogue for what was typed, or jump to
 * a page. "/" anywhere (a page with its own search box focuses that one: data-search-focus),
 * Ctrl/Cmd+K, or the rail's Search button. ↑ ↓ select, ↵ opens, Esc closes. */
import { useRouter } from "@tanstack/react-router";
import { useEffect, useRef, useState } from "react";
import { NAV_ALL, matchPages, type NavItem } from "../app/nav";
import { useI18n } from "../i18n";
import { Icon } from "./Icon";
import { useGo } from "./NavAnchor";

type Row = { kind: "search"; q: string } | { kind: "page"; item: NavItem; label: string };

export function Palette({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { t } = useI18n();
  const ref = useRef<HTMLDialogElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const [q, setQ] = useState("");
  const [sel, setSel] = useState(0);
  const router = useRouter();
  const go = useGo();

  useEffect(() => {
    const dlg = ref.current;
    if (!dlg) return;
    if (open && !dlg.open) {
      setQ("");
      setSel(0);
      dlg.showModal?.();
      input.current?.focus();
    } else if (!open && dlg.open) dlg.close();
  }, [open]);

  const pages = matchPages(
    NAV_ALL.map((item) => ({ kind: "page" as const, item, label: t(item.label) })),
    q,
  );
  const rows: Row[] = [...(q.trim() ? [{ kind: "search" as const, q: q.trim() }] : []), ...pages];

  const choose = (row: Row | undefined) => {
    if (!row) return;
    onClose();
    if (row.kind === "search") void router.navigate({ to: "/search", search: { q: row.q } });
    else go(row.item);
  };

  return (
    <dialog
      ref={ref}
      className="palette"
      aria-label={t("Search")}
      onClose={onClose}
      onClick={(e) => e.target === ref.current && onClose()}
    >
      <form
        role="search"
        onSubmit={(e) => {
          e.preventDefault();
          choose(rows[sel]);
        }}
      >
        <Icon name="search" size={18} />
        <input
          ref={input}
          value={q}
          autoComplete="off"
          enterKeyHint="search"
          placeholder={t("Search the catalogue or jump to a page")}
          aria-label={t("Search")}
          onChange={(e) => {
            setQ(e.target.value);
            setSel(0);
          }}
          onKeyDown={(e) => {
            const n = rows.length || 1;
            if (e.key === "ArrowDown") {
              setSel((s) => (s + 1) % n);
              e.preventDefault();
            } else if (e.key === "ArrowUp") {
              setSel((s) => (s - 1 + n) % n);
              e.preventDefault();
            }
          }}
        />
        <kbd>Esc</kbd>
      </form>
      <ul role="listbox" aria-label={t("Search")}>
        {rows.map((row, i) => (
          <li key={row.kind === "search" ? "q" : row.item.to} role="option" aria-selected={i === sel}>
            <button type="button" className={i === sel ? "sel" : undefined} onMouseEnter={() => setSel(i)} onClick={() => choose(row)}>
              {row.kind === "search" ? (
                <>
                  <Icon name="search" size={16} />
                  <span>
                    {t("Search the catalogue for")} <b>{row.q}</b>
                  </span>
                  <span className="hint">↵</span>
                </>
              ) : (
                <>
                  <Icon name={row.item.icon} size={16} />
                  <span>{row.label}</span>
                  <span className="hint">{t("Go to")}</span>
                </>
              )}
            </button>
          </li>
        ))}
      </ul>
      <div className="foot">
        <span>
          <kbd>↑</kbd> <kbd>↓</kbd> {t("to select")}
        </span>
        <span>
          <kbd>↵</kbd> {t("to open")}
        </span>
        <span>
          <kbd>/</kbd> {t("anywhere")}
        </span>
      </div>
    </dialog>
  );
}

/** "/" (not while typing) and Ctrl/Cmd+K open the palette; "/" on a page with its own
 * search box ([data-search-focus]) focuses that box instead. */
export function usePaletteKeys(open: () => void): void {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const typing = !!target?.closest?.("input, textarea, select, [contenteditable]");
      const slash = e.key === "/" && !typing && !e.ctrlKey && !e.metaKey && !e.altKey;
      const k = e.key === "k" && (e.ctrlKey || e.metaKey);
      if (!slash && !k) return;
      e.preventDefault();
      const own = document.querySelector<HTMLInputElement>("[data-search-focus]");
      if (own && slash) {
        own.focus();
        own.select?.();
      } else open();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open]);
}
