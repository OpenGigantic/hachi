// ============================================================
// Hachi web app: in-flight request deduplication
//
// Concurrent callers of a loader share one request instead of each sending
// their own. A caller that comes after a change (any request but a GET) gets
// a new one, because the answer to the running one can be from before it.
//
// Usage:
//   const result = await dedupe("config", () => apiGet("/config"));
// ============================================================

interface Load {
  result: Promise<unknown>;
  /** How many changes there were when it started, or null while it waits to start. */
  changesBefore: number | null;
}

const loads = new Map<string, Load>();
let changes = 0;

/** Note that the gateway answered a change, or may have made it without an answer. */
export function noteChange(): void {
  changes += 1;
}

/**
 * Run `fn`, or share the run under the same `key` that hasn't ended.
 *
 * If something changed after that run started, `fn` runs again once it has ended, so the
 * older answer can't replace the newer one.
 */
export function dedupe<T>(key: string, fn: () => Promise<T>): Promise<T> {
  const last = loads.get(key);
  if (last && (last.changesBefore ?? changes) === changes) return last.result as Promise<T>;

  const load: Load = { result: Promise.resolve(), changesBefore: null };
  const run = () => {
    load.changesBefore = changes;
    return fn();
  };
  const result = (last ? last.result.then(run, run) : run()).finally(() => {
    if (loads.get(key) === load) loads.delete(key);
  });
  load.result = result;
  loads.set(key, load);
  return result;
}
