function variableLength(value) {
  const bytes = [value & 127];
  while ((value >>= 7) > 0) bytes.unshift((value & 127) | 128);
  return bytes;
}

function encodeMidi(notes) {
  // At the default 120 BPM with 480 ticks per quarter, one second is 960 ticks.
  const events = notes.flatMap(({ startTimeSeconds, durationSeconds, pitchMidi, amplitude }) => {
    const start = Math.round(startTimeSeconds * 960);
    const end = Math.max(start + 1, Math.round((startTimeSeconds + durationSeconds) * 960));
    const velocity = Math.max(1, Math.min(127, Math.round(amplitude * 127)));
    return [{ time: start, status: 0x90, pitchMidi, velocity },
      { time: end, status: 0x80, pitchMidi, velocity: 0 }];
  }).sort((a, b) => a.time - b.time || a.status - b.status);
  const track = [];
  let previous = 0;
  for (const { time, status, pitchMidi, velocity } of events) {
    track.push(...variableLength(time - previous), status, pitchMidi, velocity);
    previous = time;
  }
  track.push(0, 0xff, 0x2f, 0);
  const header = [77, 84, 104, 100, 0, 0, 0, 6, 0, 0, 0, 1, 1, 224, 77, 84, 114, 107];
  return Uint8Array.from([...header, track.length >>> 24, (track.length >>> 16) & 255,
    (track.length >>> 8) & 255, track.length & 255, ...track]);
}

self.onmessage = async ({ data: { mono, modelUrl } }) => {
  try {
    const tf = await import("@tensorflow/tfjs");
    await tf.setBackend("cpu");
    const { BasicPitch, noteFramesToTime, outputToNotesPoly } = await import("@spotify/basic-pitch");
    const model = new BasicPitch(modelUrl);
    const frames = [], onsets = [], contours = [];
    await model.evaluateModel(mono, (f, o, c) => {
      frames.push(...f);
      onsets.push(...o);
      contours.push(...c);
    }, (progress) => self.postMessage({ progress }));
    // Match Basic Pitch 0.4.0's Python decoder defaults, including its
    // 127.7 ms minimum note length converted to 22,050 Hz / 256-hop frames.
    const notes = noteFramesToTime(outputToNotesPoly(frames, onsets, 0.5, 0.3, 11));
    const midi = encodeMidi(notes);
    self.postMessage({ midi, count: notes.length }, [midi.buffer]);
  } catch (error) {
    self.postMessage({ error: error.message });
  }
};
