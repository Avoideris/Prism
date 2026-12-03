import { describe, expect, it } from "vitest";

import { filterSkillItems, toggleAllSkillNames, toggleSkillName } from "./skillPicker";

const items = [
  { name: "api-contract", description: "OpenAPI validation", source: "local", source_url: null },
  { name: "browser-smoke", description: "Login testing", source: "github", source_url: "https://github.com/acme/test-tools" },
];

describe("searchable Skills selection", () => {
  it("searches names, descriptions and sources case-insensitively", () => {
    expect(filterSkillItems(items, "BROWSER").map((x) => x.name)).toEqual(["browser-smoke"]);
    expect(filterSkillItems(items, "openapi").map((x) => x.name)).toEqual(["api-contract"]);
    expect(filterSkillItems(items, "test-tools").map((x) => x.name)).toEqual(["browser-smoke"]);
  });

  it("preserves multi-selection and respects the workshop limit", () => {
    expect(toggleSkillName(["api-contract"], "browser-smoke", 1)).toEqual(["api-contract"]);
    expect(toggleSkillName(["api-contract"], "api-contract", 1)).toEqual([]);
    expect(toggleSkillName(["api-contract"], "browser-smoke", 8)).toEqual(["api-contract", "browser-smoke"]);
  });

  it("selects and clears all currently filtered Skills", () => {
    expect(toggleAllSkillNames(["other"], ["api-contract", "browser-smoke"])).toEqual(["other", "api-contract", "browser-smoke"]);
    expect(toggleAllSkillNames(["other", "api-contract", "browser-smoke"], ["api-contract", "browser-smoke"])).toEqual(["other"]);
  });

  it("selects only up to the configured maximum", () => {
    expect(toggleAllSkillNames(["already"], ["one", "two", "three"], 3)).toEqual(["already", "one", "two"]);
  });
});
