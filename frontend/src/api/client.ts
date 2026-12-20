/** fetch wrapper for /web/api: same-origin cookie, CSRF header on writes, JSON errors,
 * 401 -> the web login (and back to where we were). */

export class ApiError extends Error {
  status: number;
  code: string;
  constructor(status: number, message: string, code = "") {
    super(message);
    this.status = status;
    this.code = code;
  }
}

let csrfToken = "";
let csrfRefresh: (() => Promise<string>) | null = null;

/** The session's token (from GET /session) and how to get a fresh one after a 403. */
export function setCsrf(token: string, refresh?: () => Promise<string>): void {
  csrfToken = token;
  if (refresh) csrfRefresh = refresh;
}

export const BASE = "/web/api";

/** "?a=1&b=x" of the params that are set (undefined, "" and false are left out). */
export function qs(params: Record<string, string | number | boolean | undefined>): string {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== "" && v !== false) u.set(k, String(v));
  const s = u.toString();
  return s ? "?" + s : "";
}

export function loginUrl(): string {
  const here = window.location.pathname + window.location.search;
  return `/web/login?next=${encodeURIComponent(here.startsWith("/app") ? here : "/app/")}`;
}

type Init = { method?: string; body?: unknown; signal?: AbortSignal };

async function send(path: string, init: Init): Promise<Response> {
  const method = init.method ?? "GET";
  const headers: Record<string, string> = { Accept: "application/json" };
  if (init.body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET") {
    headers["X-CSRF-Token"] = csrfToken;
    headers["X-Origin"] = window.location.pathname + window.location.search;
  }
  return fetch(BASE + path, {
    method,
    headers,
    credentials: "same-origin",
    body: init.body === undefined ? undefined : JSON.stringify(init.body),
    signal: init.signal,
  });
}

async function errorOf(res: Response): Promise<ApiError> {
  let message = res.statusText || `HTTP ${res.status}`;
  let code = "";
  try {
    const body = await res.json();
    const detail = body?.detail ?? body?.error;
    if (typeof detail === "string") message = detail;
    else if (Array.isArray(detail) && detail[0]?.msg) message = detail[0].msg;
    if (typeof body?.error === "string") code = body.error;
  } catch {
    /* not JSON */
  }
  return new ApiError(res.status, message, code);
}

export async function api<T>(path: string, init: Init = {}): Promise<T> {
  let res = await send(path, init);
  if (res.status === 403 && (init.method ?? "GET") !== "GET" && csrfRefresh) {
    const body = await res.clone().json().catch(() => null);
    if (typeof body?.detail === "string" && body.detail.includes("CSRF")) {
      csrfToken = await csrfRefresh(); // the session changed (new login): once, then give up
      res = await send(path, init);
    }
  }
  if (res.status === 401) {
    window.location.assign(loginUrl());
    throw new ApiError(401, "login required");
  }
  if (!res.ok) throw await errorOf(res);
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const post = <T>(path: string, body?: unknown) => api<T>(path, { method: "POST", body });
