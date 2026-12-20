/** URL search params as plain text: `?job=123&isbn=9783…` instead of the router's default
 * JSON (`?job=%22123%22`). Every param here is flat, so values stay strings when read back
 * (an ISBN keeps its leading zero and its X); each page's validateSearch turns them into
 * the types it wants. Links from before (with JSON quotes) still read: a value that is a
 * JSON string literal is unquoted. */

export function parseSearch(searchStr: string): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [key, raw] of new URLSearchParams(searchStr.startsWith("?") ? searchStr.slice(1) : searchStr)) {
    if (key in out) continue; // the first one wins, like URLSearchParams.get
    out[key] = unquote(raw);
  }
  return out;
}

export function stringifySearch(search: Record<string, unknown>): string {
  const u = new URLSearchParams();
  for (const [key, v] of Object.entries(search)) {
    if (v === undefined || v === null) continue;
    u.set(key, typeof v === "object" ? JSON.stringify(v) : String(v as string | number | boolean));
  }
  const s = u.toString();
  return s ? `?${s}` : "";
}

function unquote(raw: string): string {
  if (raw.length >= 2 && raw.startsWith('"') && raw.endsWith('"')) {
    try {
      const v: unknown = JSON.parse(raw);
      if (typeof v === "string") return v;
    } catch {
      // not JSON: keep it as typed
    }
  }
  return raw;
}

/** A yes/no search param: `1` or `true` (a boolean from a link before it went into the URL). */
export function flag(v: unknown): true | undefined {
  return v === true || v === 1 || v === "1" || v === "true" ? true : undefined;
}
