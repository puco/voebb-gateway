import { memo } from "react";
import type { FabItem } from "./model";
import { Icon } from "../ui/Icon";

const R = 19;
const C = 2 * Math.PI * R;

/** The round job button: the kind's icon inside a progress ring (design: Jobs · Components). */
export const JobFab = memo(function JobFab({
  item,
  label,
  onClick,
}: {
  item: FabItem;
  label: string;
  onClick: () => void;
}) {
  const { state, progress } = item;
  const size = state === "queued" || state === "offline" ? 36 : 44;
  const badge =
    state === "queued" ? "clock" : state === "failed" ? "x" : state === "offline" ? "cloud-off" : null;
  return (
    <button
      type="button"
      className={`fab fab-${state}`}
      style={{ width: size, height: size }}
      onClick={onClick}
      aria-label={label}
      title={label}
    >
      <svg viewBox="0 0 44 44" className="fab-ring" aria-hidden="true">
        <circle cx="22" cy="22" r={R} className="fab-track" />
        {state === "running" ? (
          progress === null ? (
            <circle cx="22" cy="22" r={R} className="fab-arc spin" strokeDasharray={`${C * 0.28} ${C}`} />
          ) : (
            <circle
              cx="22"
              cy="22"
              r={R}
              className="fab-arc"
              strokeDasharray={C}
              strokeDashoffset={C * (1 - progress)}
            />
          )
        ) : null}
      </svg>
      <Icon name={item.icon} size={state === "running" || state === "failed" ? 20 : 16} />
      {badge ? (
        <span className="fab-badge" aria-hidden="true">
          <Icon name={badge} size={9} strokeWidth={3} />
        </span>
      ) : null}
    </button>
  );
});

export function ResultPill({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <button type="button" className="fab-pill" onClick={onClick} aria-live="polite">
      <span className="fab-pill-disc">
        <Icon name="check" size={14} strokeWidth={3} />
      </span>
      <span className="fab-pill-label">{label}</span>
    </button>
  );
}
