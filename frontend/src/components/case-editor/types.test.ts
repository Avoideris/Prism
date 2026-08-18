import { describe, expect, it } from "vitest";
import { normalizeApiSteps } from "./types";

describe("case step compatibility", () => {
  it("expands legacy api_ids into one ordered step per API", () => {
    const steps = normalizeApiSteps([
      { title: "登录流程", api_ids: [11, 12], assertions: [], extractors: [] },
    ]);

    expect(steps.map((step) => step.api_id)).toEqual([11, 12]);
    expect(steps.map((step) => step.title)).toEqual(["登录流程 1", "登录流程 2"]);
  });

  it("keeps the new single-api step shape", () => {
    expect(normalizeApiSteps([{ api_id: 7 }])).toEqual([
      { api_id: 7, api_ids: undefined },
    ]);
  });
});
