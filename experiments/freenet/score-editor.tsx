import React from "react";
import { createRoot } from "react-dom/client";
import ScoreView from "../../apps/web/src/pages/ScoreView";
import "../../apps/web/src/theme.css";
import { browserScoreRuntime } from "./browser-score";

const sessions = new WeakMap<Blob, ReturnType<typeof browserScoreRuntime>>();

export async function showScore(
  host: HTMLElement, midi: Blob, take: Blob | undefined, close: () => void,
): Promise<() => void> {
  const runId = "browser-score";
  let runtime = sessions.get(midi);
  if (!runtime) {
    runtime = browserScoreRuntime(runId, new Uint8Array(await midi.arrayBuffer()), take);
    sessions.set(midi, runtime);
  }
  const root = createRoot(host);
  root.render(<ScoreView
    runId={runId}
    midiSourced
    pairedAudioAssetId={take ? "paired-take" : null}
    api={runtime}
    allowMusicXmlImport={false}
    useBundledPiano={false}
    useSystemTextFont
    onBack={close}
  />);
  return () => root.unmount();
}
