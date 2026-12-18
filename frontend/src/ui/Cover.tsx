import { useState } from "react";
import { Icon } from "./Icon";

const MEDIA_ICON: Record<string, string> = { game: "gamepad-2", audio: "book-marked", book: "book-open" };

export function mediaIcon(media: string): string {
  const m = media.toLowerCase();
  if (/spiel|game|konsole|switch|playstation|xbox/.test(m)) return "gamepad-2";
  if (/cd|audio|hör|tonträger|mp3/.test(m)) return "book-marked";
  return MEDIA_ICON.book;
}

/** A cover image (GET /web/cover/{key}) or a quiet placeholder with the media icon. */
export function Cover({
  cover,
  media = "",
  className = "cover",
  vt,
}: {
  cover?: string | null;
  media?: string;
  className?: string;
  /** view-transition-name: the cover morphs into the item page's */
  vt?: string;
}) {
  const [failed, setFailed] = useState(false);
  const style = vt ? { viewTransitionName: "cover-" + vt.replace(/[^\w-]/g, "_") } : undefined;
  if (!cover || failed)
    return (
      <span className={className + " cover-none"} aria-hidden="true" style={style}>
        <Icon name={mediaIcon(media)} size={16} />
      </span>
    );
  return (
    <img
      className={className}
      src={`/web/cover/${encodeURIComponent(cover)}`}
      alt=""
      style={style}
      loading="lazy"
      decoding="async"
      onError={() => setFailed(true)}
    />
  );
}
