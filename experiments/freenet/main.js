import { exportProject, importProject, importMidi } from "./project-file.js";
import InlineWorker from "./worker.js?worker&inline";

const record = document.querySelector("#record");
const file = document.querySelector("#file");
const preview = document.querySelector("#preview");
const submit = document.querySelector("#submit");
const download = document.querySelector("#download");
const status = document.querySelector("#status");
const projectTitle = document.querySelector("#archive-title");
const openProject = document.querySelector("#open-project");
const openMidi = document.querySelector("#open-midi");
const downloadProject = document.querySelector("#download-project");
const editScore = document.querySelector("#edit-score");
const scoreEditor = document.querySelector("#score-editor");
let closeEditor;
let unsavedChanges = false;

const projectStatus = document.querySelector("#project-status");
let take;
let midi;
let busy = false;
let recorder;

function syncControls() {
  const recording = recorder?.state === "recording";
  submit.disabled = busy || recording || unsavedChanges || !take;
  record.disabled = busy || unsavedChanges;
  file.disabled = openProject.disabled = openMidi.disabled = busy || recording || unsavedChanges;
  downloadProject.disabled = busy || recording || unsavedChanges || (!take && !midi);
  downloadProject.title = unsavedChanges ? "Save the current revision before downloading the project." : "";
  editScore.disabled = busy || recording || unsavedChanges || !midi;
}

function showBlob(element, attribute, blob) {
  if (element.hasAttribute(attribute)) URL.revokeObjectURL(element[attribute]);
  if (blob) element[attribute] = URL.createObjectURL(blob);
  else element.removeAttribute(attribute);
  element.hidden = !blob;
}

function stage(blob, midiBlob = null) {
  closeEditor?.();
  take = blob;
  midi = midiBlob;
  showBlob(preview, "src", take);
  showBlob(download, "href", midi);
  syncControls();
  status.textContent = take ? "Take ready." : "MIDI ready.";
}

async function openFile(input, operation) {
  const selected = input.files[0];
  if (!selected) return;
  busy = true;
  syncControls();
  try { await operation(selected); }
  catch (error) { projectStatus.textContent = error.message; }
  finally {
    input.value = "";
    busy = false;
    syncControls();
  }
}

openProject.onchange = () => openFile(openProject, async (file) => {
  const project = await importProject(file);
  projectTitle.value = project.title;
  stage(project.take, project.midi);
  projectStatus.textContent = project.noteCount === null
    ? "Project opened." : `Project opened. ${project.noteCount} MIDI notes.`;
  if (project.revisionCount) projectStatus.textContent += ` Restored ${project.revisionCount} score revisions.`;
});

openMidi.onchange = () => openFile(openMidi, async (file) => {
  const imported = await importMidi(file);
  projectTitle.value = file.name.replace(/\.midi?$/i, "").slice(0, 80);
  stage(null, imported.midi);
  projectStatus.textContent = `Imported ${imported.noteCount} MIDI notes.`;
});

editScore.onclick = async () => {
  if (closeEditor) {
    closeEditor();
    return;
  }
  busy = true;
  syncControls();
  try {
    const { showScore } = await import("./score-editor.tsx");
    scoreEditor.hidden = false;
    const unmount = await showScore(scoreEditor, midi, take, () => closeEditor?.(), (pending) => {
      unsavedChanges = pending;
      syncControls();
    });
    closeEditor = () => {
      if (unsavedChanges) {
        projectStatus.textContent = "Save the current revision before closing the editor.";
        return;
      }
      unmount();
      closeEditor = undefined;
      scoreEditor.hidden = true;
      editScore.textContent = "Open score editor";
    };
    editScore.textContent = "Close score editor";
    scoreEditor.scrollIntoView();
  } catch (error) {
    scoreEditor.hidden = true;
    projectStatus.textContent = error.message;
  } finally {
    busy = false;
    syncControls();
  }
};

downloadProject.onclick = async () => {
  busy = true;
  syncControls();
  try {
    const archive = await exportProject({ title: projectTitle.value, take, midi });
    const url = URL.createObjectURL(archive);
    const link = document.createElement("a");
    link.href = url;
    link.download = "sheet-happens-project.json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    projectStatus.textContent = "Project file prepared for download.";
  } catch (error) {
    projectStatus.textContent = error.message;
  } finally {
    busy = false;
    syncControls();
  }
};

file.onchange = () => {
  if (file.files[0]) stage(file.files[0]);
};

record.onclick = async () => {
  if (recorder?.state === "recording") {
    recorder.stop();
    return;
  }
  busy = true;
  syncControls();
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
      else syncControls();
    };
    recorder.start();
    record.textContent = "Stop recording";
    status.textContent = "Recording…";
  } catch (error) {
    stream?.getTracks().forEach((track) => track.stop());
    status.textContent = `Microphone unavailable: ${error.message}`;
  } finally {
    busy = false;
    syncControls();
  }
};

submit.onclick = async () => {
  busy = true;
  syncControls();
  status.textContent = "Decoding audio…";
  let worker;
  let timeout;
  const finish = (message) => {
    clearTimeout(timeout);
    worker?.terminate();
    busy = false;
    syncControls();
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
        closeEditor?.();
        midi = new Blob([data.midi], { type: "audio/midi" });
        showBlob(download, "href", midi);
        finish(`Detected ${data.count} notes.`);
      } else status.textContent = `Detecting notes… ${Math.round(data.progress * 100)}%`;
    };
    status.textContent = "Loading transcription model…";
    worker.postMessage({ mono, modelUrl: new URL("./models/model.json", document.baseURI).href }, [mono.buffer]);
  } catch (error) {
    finish(error.message);
  }
};
