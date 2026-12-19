import {
  Activity, ArrowLeft, Ban, Barcode, BellOff, BellRing, BookMarked, BookOpen, Building2,
  CalendarClock, Check, ChevronLeft, ChevronRight, CircleAlert, CircleCheck, Clock, CloudOff,
  Dices, ExternalLink, Gamepad2, Heart, History, Hourglass, House, Info, Languages, LayoutGrid,
  LibraryBig, List, ListPlus, Loader, LogOut, MapPin, Menu, Moon, Package, Plus, RefreshCcw,
  RotateCw, Search, SearchCheck, SearchX, Settings, ShoppingBag, Sun, Ticket, Trash2,
  TriangleAlert, Undo2, Users, X, PackageCheck, Eye, EyeOff, ListOrdered, Gamepad, SlidersHorizontal,
  ChevronDown, Map as MapIcon, Star, Globe, type LucideIcon,
} from "lucide-react";

/** Every icon the app uses, by its lucide name (job rows send `icon` names). */
export const ICONS: Record<string, LucideIcon> = {
  activity: Activity, "arrow-left": ArrowLeft, ban: Ban, barcode: Barcode, "bell-off": BellOff,
  "bell-ring": BellRing, "book-marked": BookMarked, "book-open": BookOpen, "building-2": Building2,
  "calendar-clock": CalendarClock, check: Check, "chevron-left": ChevronLeft,
  "chevron-right": ChevronRight, "circle-alert": CircleAlert, "circle-check": CircleCheck,
  clock: Clock, "cloud-off": CloudOff, dices: Dices, "external-link": ExternalLink,
  "gamepad-2": Gamepad2, heart: Heart, history: History, hourglass: Hourglass, house: House,
  info: Info, languages: Languages, "layout-grid": LayoutGrid, "library-big": LibraryBig,
  list: List, "list-plus": ListPlus, loader: Loader, "log-out": LogOut, "map-pin": MapPin,
  menu: Menu, moon: Moon, package: Package, plus: Plus, "refresh-ccw": RefreshCcw,
  "rotate-cw": RotateCw, search: Search, "search-check": SearchCheck, "search-x": SearchX,
  settings: Settings, "shopping-bag": ShoppingBag, sun: Sun, ticket: Ticket, "trash-2": Trash2,
  "triangle-alert": TriangleAlert, "undo-2": Undo2, users: Users, x: X,
  "package-check": PackageCheck, eye: Eye, "eye-off": EyeOff, "list-ordered": ListOrdered,
  gamepad: Gamepad, "sliders-horizontal": SlidersHorizontal,
  "chevron-down": ChevronDown, map: MapIcon, star: Star, globe: Globe,
};

export function Icon({
  name,
  size = 18,
  className,
  strokeWidth = 2,
}: {
  name: string;
  size?: number;
  className?: string;
  strokeWidth?: number;
}) {
  const C = ICONS[name] ?? CircleAlert;
  return <C size={size} className={className} strokeWidth={strokeWidth} aria-hidden="true" />;
}
