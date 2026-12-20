import { Link } from "@tanstack/react-router";
import { Icon } from "./Icon";

/** A series tag: "Woodwalkers 3" → the series page. States (read, next ...) come from the
 * series page; here it is only the link. */
export function SeriesTag({ name, author, number }: { name: string; author?: string; number?: number | null }) {
  return (
    <Link to="/series" search={{ name, author: author || undefined }} className="series-tag">
      <Icon name="list-ordered" size={12} /> {name}
      {number !== null && number !== undefined ? ` ${number}` : ""}
    </Link>
  );
}
