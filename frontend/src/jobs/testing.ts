import type { Job } from "../api/types";

let n = 0;
export function job(over: Partial<Job> = {}): Job {
  n += 1;
  return {
    id: String(1_700_000_000_000_000 + n).padStart(16, "0"),
    kind: "refresh_loans",
    icon: "rotate-cw",
    key: "loans",
    args: {},
    account: "",
    state: "queued",
    background: false,
    done: 0,
    total: 0,
    result: {},
    error: "",
    origin: "",
    created_at: 1000 + n,
    started_at: null,
    finished_at: null,
    ...over,
  };
}
