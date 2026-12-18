/** The event stream (GET /web/api/events): EventSource with Last-Event-ID resume; after
 * repeated errors it falls back to polling the jobs and keeps trying to reconnect with a
 * growing pause (3 s .. 30 s). Back online / tab visible again: reconnect at once. */

export type StreamStatus = "connecting" | "live" | "polling" | "offline";

export type StreamHandlers = {
  job: (data: unknown) => void;
  invalidate: (keys: string[]) => void;
  reset: () => void;
  poll: () => Promise<void>;
  status?: (s: StreamStatus) => void;
};

type ES = {
  readyState: number;
  addEventListener(type: string, fn: (e: MessageEvent) => void): void;
  close(): void;
  onerror: ((e: Event) => void) | null;
};

export type StreamOptions = {
  url?: string;
  EventSource?: new (url: string) => ES;
  setTimeout?: (fn: () => void, ms: number) => unknown;
  clearTimeout?: (id: unknown) => void;
  pollMs?: number;
};

export class JobStream {
  lastId: number | null = null;
  status: StreamStatus = "connecting";
  private es: ES | null = null;
  private errors = 0;
  private backoff = 3000;
  private reconnectTimer: unknown = null;
  private pollTimer: unknown = null;
  private closed = false;
  private readonly url: string;
  private readonly ES: new (url: string) => ES;
  private readonly set: (fn: () => void, ms: number) => unknown;
  private readonly clear: (id: unknown) => void;
  private readonly pollMs: number;
  private readonly h: StreamHandlers;

  constructor(handlers: StreamHandlers, opts: StreamOptions = {}) {
    this.h = handlers;
    this.url = opts.url ?? "/web/api/events";
    this.ES = opts.EventSource ?? (globalThis.EventSource as unknown as new (url: string) => ES);
    this.set = opts.setTimeout ?? ((fn, ms) => globalThis.setTimeout(fn, ms));
    this.clear = opts.clearTimeout ?? ((id) => globalThis.clearTimeout(id as number));
    this.pollMs = opts.pollMs ?? 3000;
  }

  private setStatus(s: StreamStatus) {
    if (this.status !== s) {
      this.status = s;
      this.h.status?.(s);
    }
  }

  private track(e: MessageEvent) {
    const id = Number(e.lastEventId);
    if (e.lastEventId && Number.isFinite(id)) this.lastId = id;
  }

  connect(): void {
    if (this.closed) return;
    this.clear(this.reconnectTimer);
    this.reconnectTimer = null;
    this.es?.close();
    const url = this.lastId !== null ? `${this.url}?last=${this.lastId}` : this.url;
    const es = new this.ES(url);
    this.es = es;
    const parse = (e: MessageEvent) => {
      this.track(e);
      try {
        return JSON.parse(e.data as string);
      } catch {
        return null;
      }
    };
    es.addEventListener("hello", (e) => {
      const data = parse(e);
      if (this.lastId === null && typeof data?.last_id === "number") this.lastId = data.last_id;
      this.errors = 0;
      this.backoff = 3000;
      this.stopPolling();
      this.setStatus("live");
    });
    es.addEventListener("job", (e) => this.h.job(parse(e)));
    es.addEventListener("invalidate", (e) => {
      const data = parse(e);
      if (Array.isArray(data?.keys)) this.h.invalidate(data.keys as string[]);
    });
    es.addEventListener("reset", (e) => {
      parse(e);
      this.h.reset();
    });
    es.onerror = () => {
      this.errors += 1;
      // the browser retries by itself (retry: 3000); give up on it after a few failures
      if (es.readyState === 2 || this.errors >= 3) {
        es.close();
        if (this.es === es) this.es = null;
        this.startPolling();
        this.scheduleReconnect();
      }
    };
  }

  private scheduleReconnect() {
    if (this.closed || this.reconnectTimer) return;
    const wait = this.backoff;
    this.backoff = Math.min(this.backoff * 2, 30_000);
    this.reconnectTimer = this.set(() => {
      this.reconnectTimer = null;
      this.errors = 0;
      this.connect();
    }, wait);
  }

  private startPolling() {
    if (this.pollTimer || this.closed) return;
    this.setStatus(typeof navigator !== "undefined" && navigator.onLine === false ? "offline" : "polling");
    const tick = async () => {
      if (this.closed || !this.pollTimer) return;
      try {
        await this.h.poll();
      } catch {
        /* next tick */
      }
      if (this.pollTimer) this.pollTimer = this.set(tick, this.pollMs);
    };
    this.pollTimer = this.set(tick, 0);
  }

  private stopPolling() {
    this.clear(this.pollTimer);
    this.pollTimer = null;
  }

  /** Network back, or the tab visible again: try the stream now. */
  wake(): void {
    if (this.closed || this.status === "live") return;
    this.backoff = 3000;
    this.connect();
  }

  offline(): void {
    this.setStatus("offline");
  }

  close(): void {
    this.closed = true;
    this.stopPolling();
    this.clear(this.reconnectTimer);
    this.es?.close();
    this.es = null;
  }
}
