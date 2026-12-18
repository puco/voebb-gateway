import { useRef, useState, type ReactNode } from "react";
import { Icon } from "./Icon";
import { armed, lockAxis, rowOffset, startsSwipe } from "./swipe";

export type SwipeAction = {
  label: string;
  sub?: string;
  icon: string;
  /** css color token: brand, mark, line ... */
  tone: "brand" | "mark" | "line";
  /** why this direction does nothing (the track says it, the row resists) */
  refused?: string;
  onCommit: () => void;
};

/** A row you can swipe: right (e.g. into the bag) and left (e.g. renew). Buttons inside the
 * row offer the same actions, so nothing depends on the gesture. */
export function SwipeRow({
  right,
  left,
  children,
  className = "",
}: {
  right?: SwipeAction;
  left?: SwipeAction;
  children: ReactNode;
  className?: string;
}) {
  const node = useRef<HTMLDivElement>(null);
  const g = useRef<{ x: number; y: number; axis: "x" | "y" | null; width: number; armed: boolean } | null>(null);
  const [dx, setDx] = useState(0);
  const [active, setActive] = useState(false);
  const [leaving, setLeaving] = useState<0 | 1 | -1>(0);
  const [width, setWidth] = useState(390);
  const swiped = useRef(false);

  const actionFor = (d: number) => (d > 0 ? right : d < 0 ? left : undefined);
  const allowedFor = (d: number): boolean | null => {
    const a = actionFor(d);
    return a ? !a.refused : null;
  };

  const down = (e: React.PointerEvent) => {
    if (e.pointerType === "mouse" && e.button !== 0) return;
    swiped.current = false;
    if (!startsSwipe(e.clientX)) return;
    const w = node.current?.offsetWidth ?? 390;
    g.current = { x: e.clientX, y: e.clientY, axis: null, width: w, armed: false };
    setWidth(w);
  };
  const move = (e: React.PointerEvent) => {
    const s = g.current;
    if (!s) return;
    const mx = e.clientX - s.x;
    const my = e.clientY - s.y;
    if (s.axis === null) {
      s.axis = lockAxis(mx, my);
      if (s.axis === "x") {
        swiped.current = true;
        (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId);
        setActive(true);
      }
      if (s.axis !== "x") return;
    }
    if (s.axis !== "x") return;
    const off = rowOffset(mx, allowedFor(mx));
    const now = allowedFor(mx) === true && armed(mx, s.width);
    if (now !== s.armed) {
      s.armed = now;
      if (now) navigator.vibrate?.(10);
    }
    setDx(off);
  };
  const up = () => {
    const s = g.current;
    g.current = null;
    if (!s || s.axis !== "x") return;
    setActive(false);
    const action = actionFor(dx);
    if (s.armed && action && !action.refused) {
      const dir = dx > 0 ? 1 : -1;
      if (dir === 1) {
        setLeaving(1); // slides out, the list moves it (FLIP) after the commit
        window.setTimeout(() => {
          action.onCommit();
          setLeaving(0);
          setDx(0);
        }, 160);
      } else {
        action.onCommit();
        setDx(0);
      }
      return;
    }
    setDx(0);
  };

  const shown = dx > 0 ? right : dx < 0 ? left : undefined;
  const isArmed = !!shown && !shown.refused && armed(dx, width);
  return (
    <div className={"swipe " + className} ref={node}>
      {shown ? (
        <div
          className={`swipe-track tone-${shown.refused ? "line" : shown.tone} ${dx > 0 ? "from-left" : "from-right"}${isArmed ? " armed" : ""}`}
          aria-hidden="true"
        >
          <span className="swipe-label">
            <Icon name={shown.refused ? "ban" : shown.icon} size={20} />
            <span>
              <b>{shown.refused ? shown.label : shown.label}</b>
              <small>{shown.refused ?? shown.sub}</small>
            </span>
          </span>
        </div>
      ) : null}
      <div
        className={"swipe-row" + (active ? " dragging" : "") + (leaving ? " leaving" : "")}
        style={{ transform: leaving ? "translateX(105%)" : dx ? `translateX(${dx}px)` : undefined }}
        onPointerDown={down}
        onPointerMove={move}
        onPointerUp={up}
        onPointerCancel={up}
        onClickCapture={(e) => {
          // the click that ends a swipe is not a tap on the row
          if (swiped.current) {
            e.stopPropagation();
            e.preventDefault();
          }
          swiped.current = false;
        }}
      >
        {children}
      </div>
    </div>
  );
}
