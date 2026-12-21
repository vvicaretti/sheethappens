import { describe, expect, it } from "vitest";
import { parseRunSettings } from "./runSettings";

describe("parseRunSettings (RunCreate contract, services/api/routers/runs.py)", () => {
  it("defaults to composition with bpm and grid unset", () => {
    expect(parseRunSettings("composition", "", "")).toEqual({
      ok: true,
      settings: { mode: "composition", bpm: null, gridSubdivision: null, firstBeat: null },
    });
  });

  it("accepts bpm and grid within the documented bounds", () => {
    expect(parseRunSettings("performance", "120", "4")).toEqual({
      ok: true,
      settings: { mode: "performance", bpm: 120, gridSubdivision: 4, firstBeat: null },
    });
    expect(parseRunSettings("composition", "20", "1")).toMatchObject({ ok: true });
    expect(parseRunSettings("composition", "400", "64")).toMatchObject({ ok: true });
  });

  it("accepts a first-beat override within the documented bounds", () => {
    expect(parseRunSettings("performance", "", "", "1.5")).toEqual({
      ok: true,
      settings: { mode: "performance", bpm: null, gridSubdivision: null, firstBeat: 1.5 },
    });
    expect(parseRunSettings("performance", "", "", "0")).toMatchObject({ ok: true });
    expect(parseRunSettings("performance", "", "", "3600")).toMatchObject({ ok: true });
  });

  it("rejects a first-beat override outside 0–3600", () => {
    expect(parseRunSettings("performance", "", "", "-1")).toMatchObject({ ok: false });
    expect(parseRunSettings("performance", "", "", "3601")).toMatchObject({ ok: false });
    expect(parseRunSettings("performance", "", "", "abc")).toMatchObject({ ok: false });
  });

  it("rejects bpm outside 20–400", () => {
    expect(parseRunSettings("composition", "19", "")).toMatchObject({ ok: false });
    expect(parseRunSettings("composition", "401", "")).toMatchObject({ ok: false });
    expect(parseRunSettings("composition", "abc", "")).toMatchObject({ ok: false });
  });

  it("rejects grid subdivisions that do not divide 960", () => {
    expect(parseRunSettings("composition", "", "7")).toMatchObject({ ok: false });
    expect(parseRunSettings("composition", "", "65")).toMatchObject({ ok: false });
    expect(parseRunSettings("composition", "", "0")).toMatchObject({ ok: false });
    expect(parseRunSettings("composition", "", "8")).toMatchObject({ ok: true });
  });

  it("rejects unknown modes", () => {
    expect(parseRunSettings("live", "120", "")).toMatchObject({ ok: false });
  });
});
