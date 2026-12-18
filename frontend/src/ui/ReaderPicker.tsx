import { useReader } from "../hooks/reader";
import { useI18n } from "../i18n";
import { Chip } from "./Page";

/** "For": whose wishlist, series progress and libraries the pages show. */
export function ReaderPicker() {
  const { t } = useI18n();
  const { reader, readers, setReader } = useReader();
  if (readers.length < 2) return null;
  return (
    <div className="chips" role="radiogroup" aria-label={t("For")}>
      <span className="chips-label">{t("For")}</span>
      {readers.map((r) => (
        <Chip key={r.id} active={r.id === reader} onClick={() => setReader(r.id)}>
          {r.name}
        </Chip>
      ))}
    </div>
  );
}
