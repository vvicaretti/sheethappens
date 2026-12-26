import InlineWorker from "./worker.js?worker&inline";

const RATE = 22050;
const MAX_TAKE_BYTES = 16 * 1024 * 1024;

type WorkerResult =
  | { error: string }
  | { midi: Uint8Array<ArrayBuffer>; count: number }
  | { progress: number };

export async function transcribe(take: Blob, onStatus: (status: string) => void): Promise<{
  midi: Blob; count: number;
}> {
  if (take.size > MAX_TAKE_BYTES) throw new Error("Choose an audio file of 16 MB or less.");
  onStatus("Decoding audio…");
  const decoder = new OfflineAudioContext(1, 1, RATE);
  const decoded = await decoder.decodeAudioData(await take.arrayBuffer());
  if (decoded.duration > 30) throw new Error("Choose a clip of 30 seconds or less.");
  const context = new OfflineAudioContext(1, decoded.length, RATE);
  const source = context.createBufferSource();
  source.buffer = decoded;
  source.connect(context.destination);
  source.start();
  const mono = (await context.startRendering()).getChannelData(0);

  onStatus("Loading transcription model…");
  const worker = new InlineWorker();
  return new Promise((resolve, reject) => {
    const timeout = window.setTimeout(() => fail("The worker did not finish within 30 seconds."), 30_000);
    const finish = () => {
      window.clearTimeout(timeout);
      worker.terminate();
    };
    function fail(message: string) {
      finish();
      reject(new Error(message));
    }
    worker.onerror = (error) => fail(error.message || "The gateway could not start the worker.");
    worker.onmessage = ({ data }: MessageEvent<WorkerResult>) => {
      if ("error" in data) fail(data.error);
      else if ("midi" in data) {
        finish();
        resolve({ midi: new Blob([data.midi], { type: "audio/midi" }), count: data.count });
      } else onStatus(`Detecting notes… ${Math.round(data.progress * 100)}%`);
    };
    try {
      const modelUrl = new URL("./models/model.json", document.baseURI).href;
      worker.postMessage({ mono, modelUrl }, [mono.buffer]);
    } catch (error) {
      fail(error instanceof Error ? error.message : String(error));
    }
  });
}
