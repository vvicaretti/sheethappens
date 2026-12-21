import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// Shared mutable state the mocked hooks read/write (vi.hoisted keeps it
// visible inside the mock factory and the tests).
const harness = vi.hoisted(() => ({
  effects: [] as Array<() => unknown>,
  stateBox: { value: undefined as unknown },
}));

vi.mock("react", async (importOriginal) => {
  const actual = await importOriginal<typeof import("react")>();
  return {
    ...actual,
    useState: (init: unknown) => {
      harness.stateBox.value = init;
      return [
        harness.stateBox.value,
        (update: unknown) => {
          harness.stateBox.value =
            typeof update === "function"
              ? (update as (prev: unknown) => unknown)(harness.stateBox.value)
              : update;
        },
      ];
    },
    useEffect: (fn: () => unknown) => {
      harness.effects.push(fn);
    },
  };
});

import type { Run } from "../api/client";
import { useRunStage, type RunStageResult } from "./runStage";

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  url: string;
  onmessage: ((m: { data: string }) => void) | null = null;
  closed = false;

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  close(): void {
    this.closed = true;
  }

  emit(event: unknown): void {
    this.onmessage?.({ data: JSON.stringify(event) });
  }
}

const fetchMock = vi.fn<(input: unknown, init?: unknown) => Promise<Response>>();

const run: Run = {
  id: "r_1",
  projectId: "p_1",
  assetId: "a_1",
  midiAssetId: null,
  status: "queued",
  stage: "queued",
  attempts: 0,
  engine: { name: "engine", version: "1" },
  settings: { mode: "composition", bpm: null, gridSubdivision: null, firstBeat: null },
  errorCode: null,
  errorMessage: null,
  createdAt: "2026-01-01T00:00:00Z",
  finishedAt: null,
};

/** Mount the hook like React would: run the registered effect, keep the
 * cleanup for later. */
function mountHook(runId: string) {
  harness.effects.length = 0;
  const state = useRunStage(runId);
  const effect = harness.effects[0]!;
  const cleanup = effect() as void | (() => void);
  return {
    get value(): RunStageResult {
      return harness.stateBox.value as RunStageResult;
    },
    unmount(): void {
      (cleanup as (() => void) | undefined)?.();
    },
  };
}

/** Let the mocked promise chain settle (microtasks + a macrotask). */
const settle = () => new Promise<void>((resolve) => setTimeout(resolve, 0));

beforeEach(() => {
  FakeEventSource.instances = [];
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("EventSource", FakeEventSource);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("useRunStage (GET snapshot + SSE wiring)", () => {
  it("an empty runId does nothing (no fetch, no stream, null state)", () => {
    const hook = mountHook("");
    expect(fetchMock).not.toHaveBeenCalled();
    expect(FakeEventSource.instances).toHaveLength(0);
    expect(hook.value).toEqual({ run: null, stage: null, error: null });
  });

  it("seeds state from the GET snapshot and subscribes while non-terminal", async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify(run), { status: 200 }));
    const hook = mountHook("r_1");
    await settle();

    expect(fetchMock.mock.lastCall![0]).toBe("/api/v1/runs/r_1");
    expect(hook.value.error).toBeNull();
    expect(hook.value.run).toEqual(run);
    expect(hook.value.stage).toEqual({
      status: "queued",
      stage: "queued",
      attempts: 0,
      errorCode: null,
      errorMessage: null,
      terminal: null,
    });
    // subscribed exactly once, against the module-default (empty) base
    expect(FakeEventSource.instances).toHaveLength(1);
    expect(FakeEventSource.instances[0]!.url).toBe("/api/v1/runs/r_1/events");
  });

  it("folds live SSE events into the staged state and closes on a terminal event", async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify(run), { status: 200 }));
    const hook = mountHook("r_1");
    await settle();

    const es = FakeEventSource.instances[0]!;
    es.emit({ event: "stage", stage: "publish" });
    expect(hook.value.stage?.stage).toBe("publish");
    expect(hook.value.stage?.status).toBe("queued"); // status only in the snapshot

    es.emit({ event: "failed", errorCode: "ENGINE_UNAVAILABLE", message: "cap reached" });
    expect(hook.value.stage).toMatchObject({
      status: "failed",
      terminal: "failed",
      errorCode: "ENGINE_UNAVAILABLE",
      errorMessage: "cap reached",
    });
    expect(es.closed).toBe(true); // terminal event tears the stream down
  });

  it("a terminal snapshot needs no stream (no EventSource is created)", async () => {
    fetchMock.mockResolvedValue(
      new Response(
        JSON.stringify({
          ...run,
          status: "succeeded",
          stage: "publish",
          finishedAt: "2026-01-01T00:01:00Z",
        }),
        { status: 200 },
      ),
    );
    const hook = mountHook("r_1");
    await settle();

    expect(FakeEventSource.instances).toHaveLength(0);
    expect(hook.value.stage?.terminal).toBe("succeeded");
    expect(hook.value.stage?.stage).toBe("publish");
  });

  it("surfaces a GET failure as the hook error", async () => {
    fetchMock.mockRejectedValue(new Error("network down"));
    const hook = mountHook("r_1");
    await settle();

    expect(hook.value).toEqual({ run: null, stage: null, error: "network down" });
    expect(FakeEventSource.instances).toHaveLength(0);
  });

  it("stringifies non-Error rejections", async () => {
    fetchMock.mockRejectedValue("boom");
    const hook = mountHook("r_1");
    await settle();
    expect(hook.value.error).toBe("boom");
  });

  it("cleanup ignores a late snapshot (disposed before the GET resolved)", async () => {
    let resolve!: (r: Response) => void;
    fetchMock.mockImplementation(
      () => new Promise<Response>((res) => (resolve = res)),
    );
    const hook = mountHook("r_1");
    hook.unmount();
    resolve(new Response(JSON.stringify(run), { status: 200 }));
    await settle();

    expect(hook.value).toEqual({ run: null, stage: null, error: null });
    expect(FakeEventSource.instances).toHaveLength(0);
  });

  it("cleanup closes the stream and ignores late events", async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify(run), { status: 200 }));
    const hook = mountHook("r_1");
    await settle();

    const es = FakeEventSource.instances[0]!;
    expect(es.closed).toBe(false);
    hook.unmount();
    expect(es.closed).toBe(true); // the effect cleanup closes the stream

    const before = hook.value;
    es.emit({ event: "stage", stage: "publish" });
    es.emit({ event: "succeeded" });
    expect(hook.value).toBe(before); // no state moved after unmount
  });

  it("re-subscribes from scratch when the runId changes (remount)", async () => {
    // a fresh Response per call: a Response body is single-use
    fetchMock.mockImplementation(() => Promise.resolve(new Response(JSON.stringify(run), { status: 200 })));
    const first = mountHook("r_1");
    await settle();
    expect(FakeEventSource.instances).toHaveLength(1);
    first.unmount();

    const second = mountHook("r_2");
    await settle();
    expect(FakeEventSource.instances).toHaveLength(2);
    expect(FakeEventSource.instances[1]!.url).toBe("/api/v1/runs/r_2/events");
    expect(fetchMock.mock.lastCall![0]).toBe("/api/v1/runs/r_2");
    expect(second.value.run).toEqual(run); // the stub returns the same snapshot
  });
});
