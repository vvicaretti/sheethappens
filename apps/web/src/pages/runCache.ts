import type { RunSettings } from "../api/client";

export interface CachedRun {
  runId: string;
  status: string;
  /** Settings captured at submission — the retry affordance prefers them
   * (they survive offline/reload without a network fetch); RunOut.settings
   * is the server-side fallback. */
  settings: RunSettings | null;
  updatedAt: string;
}

export type RunCache = Record<string, CachedRun>; // projectId → latest observed run

const KEY = "sheetright.runCache.v1";
const TERMINAL = ["succeeded", "failed", "cancelled"];

type StorageLike = Pick<Storage, "getItem" | "setItem">;

export function loadRunCache(storage: StorageLike = localStorage): RunCache {
  try {
    const raw = storage.getItem(KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as unknown;
    if (typeof parsed !== "object" || parsed === null) return {};
    return parsed as RunCache;
  } catch {
    return {};
  }
}

export function saveRunCache(storage: StorageLike, cache: RunCache): void {
  try {
    storage.setItem(KEY, JSON.stringify(cache));
  } catch {
    // private mode / quota — the cache is best-effort by design
  }
}

/**
 * Record one observation for `pid`. A non-terminal status never overwrites a
 * terminal one (a stale SSE replay must not resurrect a finished run);
 * settings are preserved unless supplied.
 */
export function recordRun(
  storage: StorageLike,
  pid: string,
  entry: { runId: string; status: string; settings?: RunSettings },
): void {
  const cache = loadRunCache(storage);
  const prev = cache[pid];
  const replacing = prev?.runId !== entry.runId;
  if (!replacing && prev && TERMINAL.includes(prev.status) && !TERMINAL.includes(entry.status)) {
    return;
  }
  cache[pid] = {
    runId: entry.runId,
    status: entry.status,
    settings: entry.settings ?? (replacing ? null : prev?.settings ?? null),
    updatedAt: new Date().toISOString(),
  };
  saveRunCache(storage, cache);
}

export function latestRunFor(storage: StorageLike, pid: string): CachedRun | null {
  return loadRunCache(storage)[pid] ?? null;
}

/**
 * Latest-run status for the library: the authoritative
 * GET /projects/{pid}/runs result is merged over the cached entry. A
 * non-terminal fresh status never overrides a terminal one for the same run
 * (a stale replay must not resurrect a finished run); creation settings ride
 * along when the run id matches.
 */
export function effectiveRunStatus(
  cached: CachedRun | null,
  fresh: { runId: string; status: string } | null,
): CachedRun | null {
  if (!fresh) return cached;
  const sameRun = cached?.runId === fresh.runId;
  if (sameRun && cached && TERMINAL.includes(cached.status) && !TERMINAL.includes(fresh.status)) {
    return cached;
  }
  return {
    runId: fresh.runId,
    status: fresh.status,
    settings: sameRun ? (cached?.settings ?? null) : null,
    updatedAt: new Date().toISOString(),
  };
}
