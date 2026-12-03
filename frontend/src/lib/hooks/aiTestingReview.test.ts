import { expect, it, vi } from "vitest";

const post = vi.fn(async (url: string) => ({
  data: url.endsWith("approve-all")
    ? { ids: [12, 14], reviewed: 2, skipped: 1 }
    : { record_id: 42 },
}));
const mutate = vi.fn(async () => undefined);

vi.mock("../api", () => ({ default: { post } }));
vi.mock("swr", () => ({ mutate }));
vi.mock("../swr", () => ({ useApi: () => ({}) }));

const { approveAllAITestDrafts, runAITestCases, runAITestPrecheck } = await import("./aiTesting");

it("reviews the job's current phase and returns ids ready for publication", async () => {
  const result = await approveAllAITestDrafts(7);
  expect(post).toHaveBeenCalledWith("/ai-testing/jobs/7/cases/approve-all", {});
  expect(result).toEqual({ ids: [12, 14], reviewed: 2, skipped: 1 });
  expect(mutate).toHaveBeenCalledWith("/ai-testing/jobs/7");
});

it("starts execution for published workshop cases", async () => {
  const result = await runAITestCases(7);
  expect(post).toHaveBeenCalledWith("/ai-testing/jobs/7/run-cases", {});
  expect(result).toEqual({ record_id: 42 });
  expect(mutate).toHaveBeenCalledWith("/ai-testing/jobs/7");
});

it("starts an optional login precheck", async () => {
  const result = await runAITestPrecheck(7);
  expect(post).toHaveBeenCalledWith("/ai-testing/jobs/7/precheck", {});
  expect(result).toEqual({ record_id: 42 });
});
