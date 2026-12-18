import { useEffect, useRef, useState, type ReactNode } from "react";
import { Icon } from "./Icon";

const LOCK = 64;

/** The installed app has no reload: pull the page down at the top; at 64 px the ring locks,
 * letting go starts the refresh (a job - it lands in the dock). */
export function PullToRefresh({ onRefresh, children, label }: { onRefresh: () => void; children: ReactNode; label: string }) {
  const [pull, setPull] = useState(0);
  const start = useRef<number | null>(null);
  const pullRef = useRef(0);
  const refresh = useRef(onRefresh);
  useEffect(() => {
    refresh.current = onRefresh;
  });
  useEffect(() => {
    const down = (e: TouchEvent) => {
      start.current = window.scrollY <= 0 ? e.touches[0].clientY : null;
    };
    const move = (e: TouchEvent) => {
      if (start.current === null) return;
      const d = e.touches[0].clientY - start.current;
      if (d <= 0 || window.scrollY > 0) {
        pullRef.current = 0;
        setPull(0);
        return;
      }
      const eased = Math.min(110, d * 0.55);
      if (eased >= LOCK && pullRef.current < LOCK) navigator.vibrate?.(10);
      pullRef.current = eased;
      setPull(eased);
    };
    const end = () => {
      if (pullRef.current >= LOCK) refresh.current();
      start.current = null;
      pullRef.current = 0;
      setPull(0);
    };
    window.addEventListener("touchstart", down, { passive: true });
    window.addEventListener("touchmove", move, { passive: true });
    window.addEventListener("touchend", end);
    window.addEventListener("touchcancel", end);
    return () => {
      window.removeEventListener("touchstart", down);
      window.removeEventListener("touchmove", move);
      window.removeEventListener("touchend", end);
      window.removeEventListener("touchcancel", end);
    };
  }, []);
  return (
    <>
      <div
        className={"ptr" + (pull >= LOCK ? " locked" : "")}
        style={{ height: pull, opacity: Math.min(1, pull / LOCK) }}
        aria-hidden={pull === 0}
        aria-label={label}
      >
        <span className="ptr-ring" style={{ transform: `rotate(${pull * 4}deg)` }}>
          <Icon name="rotate-cw" size={16} />
        </span>
      </div>
      {children}
    </>
  );
}
