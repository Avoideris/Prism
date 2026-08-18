import { describe, expect, it } from "vitest";
import {
  parseBody,
  parseKV,
  parsePrecondition,
  serializeBody,
  serializeKV,
  serializePrecondition,
} from "./model";

describe("API editor model", () => {
  it("round-trips key/value rows and ignores empty rows", () => {
    const serialized = serializeKV([
      { key: " Content-Type ", value: "application/json", comment: " JSON " },
      { key: "", value: "", comment: "" },
    ]);

    expect(serialized).toBe(
      JSON.stringify([{ key: "Content-Type", value: "application/json", comment: "JSON" }])
    );
    expect(parseKV(serialized)).toEqual([
      { key: "Content-Type", value: "application/json", comment: "JSON" },
    ]);
  });

  it("keeps legacy JSON bodies and structured form bodies compatible", () => {
    expect(parseBody('{"enabled":true}')).toEqual({
      type: "json",
      content: '{"enabled":true}',
      form: [],
    });

    const formBody = {
      type: "form" as const,
      content: "",
      form: [{ key: " username ", value: "admin", comment: " account " }],
    };
    expect(parseBody(serializeBody(formBody))).toEqual({
      type: "form",
      content: "",
      form: [{ key: "username", value: "admin", comment: "account" }],
    });
  });

  it("normalizes precondition dependencies without losing scripts", () => {
    const serialized = serializePrecondition({
      pre_language: "python",
      pre_script: "set_var('token', 'x')",
      pre_dependencies: [
        { name: "requests", version: "2.32.0" },
        { name: "", version: "" },
      ],
    });

    expect(parsePrecondition(serialized)).toEqual({
      pre_language: "python",
      pre_script: "set_var('token', 'x')",
      pre_dependencies: [{ name: "requests", version: "2.32.0" }],
    });
  });
});
