import React from "react";
import { createRoot } from "react-dom/client";
import ScoreView from "../../apps/web/src/pages/ScoreView";
import "../../apps/web/src/theme.css";
import { BROWSER_RUN_ID, getScoreSession } from "../../apps/web/src/freenet/score-session";

export async function showScore(
  host: HTMLElement, midi: Blob, take: Blob | undefined, close: () => void,
  onUnsavedChanges: (pending: boolean) => void,
): Promise<() => void> {
  const runtime = await getScoreSession(midi, take);
  const root = createRoot(host);
  root.render(<ScoreView
    runId={BROWSER_RUN_ID}
    midiSourced
    pairedAudioAssetId={take ? "paired-take" : null}
    api={runtime}
    allowMusicXmlImport={false}
    useBundledPiano={false}
    useSystemTextFont
    onBack={close}
    onUnsavedChanges={onUnsavedChanges}
  />);
  return () => root.unmount();
}
