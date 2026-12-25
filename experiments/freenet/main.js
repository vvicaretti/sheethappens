import InlineWorker from "./worker.js?worker&inline";

const record = document.querySelector("#record");
const file = document.querySelector("#file");
const preview = document.querySelector("#preview");
const submit = document.querySelector("#submit");
const download = document.querySelector("#download");
const status = document.querySelector("#status");
let take;
let recorder;

function stage(blob) {
  take = blob;
  if (preview.src) URL.revokeObjectURL(preview.src);
  preview.src = URL.createObjectURL(blob);
  preview.hidden = false;
  submit.disabled = false;
  download.hidden = true;
  status.textContent = "Take ready.";
}

file.onchange = () => {
  if (file.files[0]) stage(file.files[0]);
};

record.onclick = async () => {
  if (recorder?.state === "recording") {
    recorder.stop();
    return;
  }
  record.disabled = true;
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: {
      echoCancellation: false, noiseSuppression: false, autoGainControl: false,
    } });
    recorder = new MediaRecorder(stream);
    const chunks = [];
    recorder.ondataavailable = ({ data }) => chunks.push(data);
    recorder.onstop = () => {
      stream.getTracks().forEach((track) => track.stop());
      record.textContent = "Start recording";
      const blob = new Blob(chunks, { type: recorder.mimeType });
      if (blob.size) stage(blob);
    };
    recorder.start();
    record.textContent = "Stop recording";
    status.textContent = "Recording…";
  } catch (error) {
    stream?.getTracks().forEach((track) => track.stop());
    status.textContent = `Microphone unavailable: ${error.message}`;
  } finally {
    record.disabled = false;
  }
};

submit.onclick = async () => {
  submit.disabled = record.disabled = file.disabled = true;
  download.hidden = true;
  status.textContent = "Decoding audio…";
  let worker;
  let timeout;
  const finish = (message) => {
    clearTimeout(timeout);
    worker?.terminate();
    submit.disabled = record.disabled = file.disabled = false;
    status.textContent = message;
  };
  try {
    // Basic Pitch expects mono audio at 22,050 Hz.
    const decoder = new OfflineAudioContext(1, 1, 22050);
    const decoded = await decoder.decodeAudioData(await take.arrayBuffer());
    if (decoded.duration > 30) throw new Error("Choose a clip of 30 seconds or less.");
    const context = new OfflineAudioContext(1, decoded.length, 22050);
    const source = context.createBufferSource();
    source.buffer = decoded;
    source.connect(context.destination);
    source.start();
    const mono = (await context.startRendering()).getChannelData(0);
    worker = new InlineWorker();
    timeout = setTimeout(() => finish("The worker did not finish within 30 seconds."), 30_000);
    worker.onerror = (error) => finish(error.message || "The gateway could not start the worker.");
    worker.onmessage = ({ data }) => {
      if (data.error) finish(data.error);
      else if (data.midi) {
        if (download.href) URL.revokeObjectURL(download.href);
        download.href = URL.createObjectURL(new Blob([data.midi], { type: "audio/midi" }));
        download.hidden = false;
        finish(`Detected ${data.count} notes.`);
      } else status.textContent = `Detecting notes… ${Math.round(data.progress * 100)}%`;
    };
    status.textContent = "Loading transcription model…";
    worker.postMessage({ mono, modelUrl: new URL("./models/model.json", document.baseURI).href }, [mono.buffer]);
  } catch (error) {
    finish(error.message);
  }
};
