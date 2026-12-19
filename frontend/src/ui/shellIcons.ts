/** Icons of the shell, Loans and Renew pages, added to the shared registry (ui/Icon.tsx)
 * here so the areas do not all edit one import list. */
import {
  ArrowDownWideNarrow, ArrowRight, Film, Headphones, Tablet, BookCheck, IdCard, Library, PanelLeftClose, PanelLeftOpen,
  RefreshCw, ShieldCheck, Sparkles, SquareCheck, User, Wifi, WifiOff,
} from "lucide-react";
import { ICONS } from "./Icon";

Object.assign(ICONS, {
  "arrow-down-wide-narrow": ArrowDownWideNarrow, "arrow-right": ArrowRight, "book-check": BookCheck,
  "id-card": IdCard, library: Library, "panel-left-close": PanelLeftClose, "panel-left-open": PanelLeftOpen,
  "refresh-cw": RefreshCw, "shield-check": ShieldCheck, sparkles: Sparkles, "square-check": SquareCheck,
  user: User, wifi: Wifi, "wifi-off": WifiOff, film: Film, headphones: Headphones, tablet: Tablet,
});
