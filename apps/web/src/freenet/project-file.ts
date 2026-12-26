import { parseBrowserScoreSettings, type BrowserScoreSettings } from "./score-settings";
import { archiveScoreSession, restoreScoreSession } from "./score-session";
import { parseMidi } from "../pages/midi";

const FORMAT = "sheethappens-freenet-project";
const MAX_MEDIA_BYTES = 16 * 1024 * 1024;
const MAX_ARCHIVE_BYTES = 24 * 1024 * 1024;

function encodeBlob(blob: Blob | null): Promise<string | null> {
  if (!blob) return Promise.resolve(null);
  if (blob.size > MAX_MEDIA_BYTES) throw new Error("The audio or MIDI exceeds the 16 MB project limit.");
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("Could not read the project media."));
    reader.onload = () => {
      const result = typeof reader.result === "string" ? reader.result.split(",", 2)[1] : undefined;
      if (result === undefined) reject(new Error("Could not encode the project media."));
      else resolve(result);
    };
    reader.readAsDataURL(blob);
  });
}

function decodeBytes(value: unknown) {
  if (typeof value !== "string" || value.length > Math.ceil(MAX_MEDIA_BYTES / 3) * 4) {
    throw new Error("Invalid or oversized project media.");
  }
  const bytes = Uint8Array.from(atob(value), (char) => char.charCodeAt(0));
  if (bytes.length > MAX_MEDIA_BYTES) throw new Error("Project media exceeds 16 MB.");
  return bytes;
}

export async function exportProject({ title, take, midi, settings = null }: {
  title: string; take: Blob | null; midi: Blob | null; settings?: BrowserScoreSettings | null;
}) {
  if (settings !== null) settings = parseBrowserScoreSettings(settings);
  const revisions = archiveScoreSession(midi);
  const audioType = take ? (take.type.startsWith("audio/") ? take.type.split(";")[0] : "application/octet-stream") : null;
  const audio = take ? { type: audioType, data: await encodeBlob(take) } : null;
  const data = JSON.stringify({ format: FORMAT, version: 3, title, audio, midi: await encodeBlob(midi), revisions, settings });
  const result = new Blob([data], { type: "application/json" });
  if (result.size > MAX_ARCHIVE_BYTES) throw new Error("This project exceeds the 24 MB archive limit.");
  return result;
}

export async function importProject(file: File) {
  if (file.size > MAX_ARCHIVE_BYTES) throw new Error("This project exceeds the 24 MB archive limit.");
  const project = JSON.parse(await file.text());
  if (project?.format !== FORMAT || ![1, 2, 3].includes(project.version)) throw new Error("Unsupported project file.");
  if (typeof project.title !== "string" || project.title.length > 80) throw new Error("Invalid project title.");
  let take = null;
  if (project.audio !== null) {
    const { type, data } = project.audio ?? {};
    if (typeof type !== "string" || !/^(?:audio\/[a-z0-9.+-]+|application\/octet-stream)(?:;codecs=[a-z0-9.,-]+)?$/i.test(type)) {
      throw new Error("Invalid project audio type.");
    }
    take = new Blob([decodeBytes(data)], { type });
  }
  const revisions = project.version === 1 ? null : project.revisions;
  const settings = project.version === 3 && project.settings !== null
    ? parseBrowserScoreSettings(project.settings) : null;
  if (revisions !== null && !Array.isArray(revisions)) throw new Error("Invalid score revision history.");
  let midi = null;
  let noteCount = null;
  if (project.midi !== null) {
    const bytes = decodeBytes(project.midi);
    noteCount = parseMidi(bytes).notes.length;
    midi = new Blob([bytes], { type: "audio/midi" });
    if (revisions !== null) restoreScoreSession(midi, bytes, take, revisions, settings);
  }
  if (!midi && revisions !== null) throw new Error("Score revisions require source MIDI.");
  if (!take && !midi) throw new Error("The project has no audio or MIDI.");
  return { title: project.title, take, midi, settings, noteCount, revisionCount: revisions?.length ?? 0 };
}

export async function importMidi(file: File) {
  if (file.size > MAX_MEDIA_BYTES) throw new Error("The MIDI file exceeds 16 MB.");
  const bytes = new Uint8Array(await file.arrayBuffer());
  return { midi: new Blob([bytes], { type: "audio/midi" }), noteCount: parseMidi(bytes).notes.length };
}
