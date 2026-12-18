import { JobStream } from "./stream";

class FakeES {
  static all: FakeES[] = [];
  readyState = 0;
  url: string;
  onerror: ((e: Event) => void) | null = null;
  listeners: Record<string, ((e: MessageEvent) => void)[]> = {};
  closed = false;
  constructor(url: string) {
    this.url = url;
    FakeES.all.push(this);
  }
  addEventListener(type: string, fn: (e: MessageEvent) => void) {
    (this.listeners[type] ??= []).push(fn);
  }
  emit(type: string, data: unknown, id = "") {
    for (const fn of this.listeners[type] ?? [])
      fn({ data: JSON.stringify(data), lastEventId: id } as MessageEvent);
  }
  fail(closed = false) {
    if (closed) this.readyState = 2;
    this.onerror?.(new Event("error"));
  }
  close() {
    this.closed = true;
    this.readyState = 2;
  }
}

function setup() {
  FakeES.all = [];
  const timers: { fn: () => void; ms: number }[] = [];
  const got = { jobs: [] as unknown[], keys: [] as string[][], resets: 0, polls: 0, status: [] as string[] };
  const stream = new JobStream(
    {
      job: (d) => got.jobs.push(d),
      invalidate: (k) => got.keys.push(k),
      reset: () => (got.resets += 1),
      poll: async () => {
        got.polls += 1;
      },
      status: (s) => got.status.push(s),
    },
    {
      EventSource: FakeES as never,
      setTimeout: (fn, ms) => timers.push({ fn, ms }),
      clearTimeout: () => {},
    },
  );
  return { stream, timers, got };
}

describe("event stream", () => {
  it("delivers events and remembers the last id", () => {
    const { stream, got } = setup();
    stream.connect();
    const es = FakeES.all[0];
    es.emit("hello", { last_id: 100, boot_id: 1 }, "100");
    es.emit("job", { id: "j1" }, "101");
    es.emit("invalidate", { keys: ["account:anna"] }, "102");
    es.emit("reset", {}, "103");
    expect(got.jobs).toEqual([{ id: "j1" }]);
    expect(got.keys).toEqual([["account:anna"]]);
    expect(got.resets).toBe(1);
    expect(stream.lastId).toBe(103);
    expect(got.status).toEqual(["live"]);
  });

  it("falls back to polling and reconnects with the last id", async () => {
    const { stream, timers, got } = setup();
    stream.connect();
    const es = FakeES.all[0];
    es.emit("hello", { last_id: 5 }, "5");
    es.emit("job", { id: "j" }, "7");
    es.fail(true); // the browser gave up
    expect(es.closed).toBe(true);
    expect(got.status.at(-1)).toBe("polling");
    const poll = timers.find((t) => t.ms === 0)!;
    poll.fn();
    await Promise.resolve();
    expect(got.polls).toBe(1);
    const reconnect = timers.find((t) => t.ms === 3000)!;
    reconnect.fn();
    expect(FakeES.all[1].url).toBe("/web/api/events?last=7");
    FakeES.all[1].emit("hello", { last_id: 7 });
    expect(got.status.at(-1)).toBe("live");
  });

  it("waits longer after each failed reconnect, at most 30 s", () => {
    const { stream, timers } = setup();
    stream.connect();
    for (let i = 0; i < 6; i++) {
      FakeES.all.at(-1)!.fail(true);
      timers.filter((t) => t.ms >= 3000).at(-1)!.fn();
    }
    const waits = timers.filter((t) => t.ms >= 3000).map((t) => t.ms);
    expect(waits).toEqual([3000, 6000, 12000, 24000, 30000, 30000]);
  });

  it("tolerates a couple of transient errors", () => {
    const { stream, got } = setup();
    stream.connect();
    FakeES.all[0].emit("hello", { last_id: 1 });
    FakeES.all[0].fail();
    FakeES.all[0].fail();
    expect(FakeES.all[0].closed).toBe(false);
    expect(got.status).toEqual(["live"]);
  });
});
