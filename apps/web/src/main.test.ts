import { describe, expect, it } from "vitest";
import { SheethappensApi } from "./api/client";

describe("api client", () => {
  it("exposes the API client methods", () => {
    const api = new SheethappensApi("http://localhost:8000");
    for (const m of [
      "listProjects",
      "createProject",
      "uploadAsset",
      "createRun",
      "subscribeRun",
      "runArtefact",
    ] as const) {
      expect(typeof (api as unknown as Record<string, unknown>)[m]).toBe("function");
    }
  });
});
