import type { BrowserScoreSettings } from "./score-settings";
import { browserScoreRuntime, type BrowserScoreRuntime } from "./browser-score";

export const BROWSER_RUN_ID = "browser-score";

const sessions = new WeakMap<Blob, BrowserScoreRuntime>();

export async function getScoreSession(
  midi: Blob, take?: Blob | null, settings: BrowserScoreSettings | null = null,
): Promise<BrowserScoreRuntime> {
  const existing = sessions.get(midi);
  if (existing) return existing;
  const session = browserScoreRuntime(BROWSER_RUN_ID, new Uint8Array(await midi.arrayBuffer()), take, null, settings);
  sessions.set(midi, session);
  return session;
}

export function restoreScoreSession(
  midi: Blob, bytes: Uint8Array, take: Blob | null, revisions: unknown, settings: BrowserScoreSettings | null,
): void {
  sessions.set(midi, browserScoreRuntime(BROWSER_RUN_ID, bytes, take, revisions, settings));
}

export function archiveScoreSession(midi: Blob | null | undefined) {
  return midi ? sessions.get(midi)?.archiveRevisions() ?? null : null;
}

export function hasScoreSession(midi: Blob | null): boolean {
  return midi !== null && sessions.has(midi);
}
