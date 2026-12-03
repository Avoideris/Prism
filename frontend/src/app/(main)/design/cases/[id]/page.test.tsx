import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const source = readFileSync(new URL("./page.tsx", import.meta.url), "utf8");

describe("case save draft version", () => {
  it("clears dirty only when no edit occurred after the submitted snapshot", () => {
    expect(source).toMatch(/draftVersion\.current \+= 1/);
    expect(source).toMatch(/const submittedVersion = draftVersion\.current;[\s\S]*?await updateCase\(draft\.id, payload\);[\s\S]*?if \(draftVersion\.current === submittedVersion\) \{\s*setDirty\(false\)/);
  });
});
