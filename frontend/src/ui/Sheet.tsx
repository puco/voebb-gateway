import { useEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useI18n } from "../i18n";

/** Bottom sheet: follows the finger, settles with a spring-like ease, flick or drag down to
 * close; the scrim fades with its position. Dialog semantics: focus moves in, Escape closes,
 * focus goes back to where it was. */
export function Sheet({
  open,
  onClose,
  title,
  children,
  label,
}: {
  open: boolean;
  onClose: () => void;
  title?: ReactNode;
  children: ReactNode;
  label?: string;
}) {
  const { t } = useI18n();
  const panel = useRef<HTMLDivElement>(null);
  const [drag, setDrag] = useState<number | null>(null);
  const start = useRef<{ y: number; t: number } | null>(null);
  const [height, setHeight] = useState(400);
  const [shown, setShown] = useState(open);
  if (open && !shown) setShown(true);
  const closing = shown && !open;

  useEffect(() => {
    if (!closing) return;
    const id = window.setTimeout(() => setShown(false), 200);
    return () => window.clearTimeout(id);
  }, [closing]);

  useEffect(() => {
    if (!open) return;
    const before = document.activeElement as HTMLElement | null;
    const node = panel.current;
    node?.querySelector<HTMLElement>("button, a, input, [tabindex]")?.focus({ preventScroll: true });
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
      if (e.key === "Tab" && node) {
        const all = [...node.querySelectorAll<HTMLElement>("button, a, input, select, [tabindex]:not([tabindex='-1'])")];
        if (!all.length) return;
        const first = all[0];
        const last = all[all.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    };
    document.addEventListener("keydown", onKey);
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = "";
      before?.focus?.({ preventScroll: true });
    };
  }, [open, onClose]);

  if (!shown) return null;
  const dy = drag ?? 0;
  const fade = Math.max(0, 1 - dy / height);

  const down = (e: React.PointerEvent) => {
    start.current = { y: e.clientY, t: performance.now() };
    setHeight(panel.current?.offsetHeight ?? 400);
    (e.target as HTMLElement).setPointerCapture?.(e.pointerId);
  };
  const move = (e: React.PointerEvent) => {
    if (!start.current) return;
    setDrag(Math.max(0, e.clientY - start.current.y));
  };
  const up = (e: React.PointerEvent) => {
    if (!start.current) return;
    const d = e.clientY - start.current.y;
    const v = d / Math.max(1, performance.now() - start.current.t);
    start.current = null;
    setDrag(null);
    if (d > height * 0.3 || v > 0.6) onClose();
  };

  return createPortal(
    <div className={"sheet-root" + (closing ? " closing" : "")}>
      <div className="scrim" style={{ opacity: fade }} onClick={onClose} />
      <div
        ref={panel}
        className="sheet"
        role="dialog"
        aria-modal="true"
        aria-label={label}
        style={drag !== null ? { transform: `translateY(${dy}px)`, transition: "none" } : undefined}
      >
        <div className="sheet-grab" onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up}>
          <span className="grabber" />
          {title ? <div className="sheet-title">{title}</div> : null}
        </div>
        <div className="sheet-body">{children}</div>
        <button type="button" className="sr-only" onClick={onClose}>
          {t("Close")}
        </button>
      </div>
    </div>,
    document.body,
  );
}
