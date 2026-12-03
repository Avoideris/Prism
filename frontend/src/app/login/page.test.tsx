import { describe, expect, it } from "vitest";
import { nextAfterOpeningLogin } from "@/lib/api";

describe("nextAfterOpeningLogin", () => {
  it("keeps a deep-link destination when opening the login dialog", () => {
    expect(nextAfterOpeningLogin("/execution/records?record_id=24")).toBe(
      "/execution/records?record_id=24"
    );
  });

  it("validates an explicitly supplied destination", () => {
    expect(nextAfterOpeningLogin("/dashboard", "/ai/chat?session=7")).toBe(
      "/ai/chat?session=7"
    );
    expect(nextAfterOpeningLogin("/dashboard", "//attacker.example")).toBeNull();
  });
});
