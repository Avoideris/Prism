import { describe, expect, it } from "vitest";
import {
  createProjectDeleteImpactRequestGuard,
  reconcileDefaultEnv,
  type DefaultEnvSelection,
} from "./project";
import type { Environment } from "./types";

const initial: DefaultEnvSelection = {
  projectId: null,
  id: null,
  initialized: false,
  manuallySelected: false,
};

const envs = (...ids: number[]): Environment[] =>
  ids.map((id) => ({ id }) as Environment);

describe("reconcileDefaultEnv", () => {
  it("waits for the new project's environments before selecting its default", () => {
    const projectA = reconcileDefaultEnv(initial, 1, envs(11));
    const pendingProjectB = reconcileDefaultEnv(projectA, 2, undefined);
    const projectB = reconcileDefaultEnv(pendingProjectB, 2, envs(22));

    expect(pendingProjectB.id).toBeNull();
    expect(projectB.id).toBe(22);
  });

  it("moves off a deleted selection and preserves an explicit no-environment choice", () => {
    const selected = reconcileDefaultEnv(initial, 1, envs(11, 12));
    expect(reconcileDefaultEnv(selected, 1, envs(12)).id).toBe(12);

    const manualNone = { ...selected, id: null, manuallySelected: true };
    expect(reconcileDefaultEnv(manualNone, 1, envs(11, 12)).id).toBeNull();
  });
});

describe("project delete impact request guard", () => {
  it("ignores responses from older project requests", () => {
    const requests = createProjectDeleteImpactRequestGuard();
    const projectA = requests.begin();
    const projectB = requests.begin();

    expect(requests.isCurrent(projectA)).toBe(false);
    expect(requests.isCurrent(projectB)).toBe(true);
  });

  it("invalidates an in-flight request when the dialog closes", () => {
    const requests = createProjectDeleteImpactRequestGuard();
    const pending = requests.begin();
    requests.invalidate();

    expect(requests.isCurrent(pending)).toBe(false);
  });
});
