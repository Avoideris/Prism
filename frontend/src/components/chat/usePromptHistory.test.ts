import { describe, expect, it } from "vitest";
import { normalizePromptHistory, stepPromptHistory } from "./usePromptHistory";

describe("prompt history", () => {
  it("drops blanks and adjacent duplicates", () => {
    expect(normalizePromptHistory([" one ", "one", "", "two"])).toEqual([
      "one",
      "two",
    ]);
  });

  it("walks backward and restores the unsent draft", () => {
    const history = ["first", "second"];
    const start = { index: null, draft: "" };
    const previous = stepPromptHistory(history, "draft", "previous", start)!;
    expect(previous.value).toBe("second");
    const oldest = stepPromptHistory(
      history,
      previous.value,
      "previous",
      previous.state
    )!;
    expect(oldest.value).toBe("first");
    const newer = stepPromptHistory(history, oldest.value, "next", oldest.state)!;
    expect(newer.value).toBe("second");
    const restored = stepPromptHistory(
      history,
      newer.value,
      "next",
      newer.state
    )!;
    expect(restored.value).toBe("draft");
    expect(restored.state.index).toBeNull();
  });

  it("stays on the oldest item when pressing up repeatedly", () => {
    const first = stepPromptHistory(
      ["only"],
      "",
      "previous",
      { index: null, draft: "" }
    )!;
    expect(
      stepPromptHistory(["only"], "only", "previous", first.state)?.value
    ).toBe("only");
  });

  it("keeps only the latest 100 prompts", () => {
    const items = Array.from({ length: 105 }, (_, index) => `prompt-${index}`);
    const normalized = normalizePromptHistory(items);
    expect(normalized).toHaveLength(100);
    expect(normalized[0]).toBe("prompt-5");
    expect(normalized[99]).toBe("prompt-104");
  });
});
