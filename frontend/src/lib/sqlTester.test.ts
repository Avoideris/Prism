import { describe, expect, it } from "vitest";
import { buildSqlTestRequest, targetName } from "./sqlTester";

describe("SQL analysis target names", () => {
  it("matches Prism's project-scoped backend connection names", () => {
    expect(targetName({ project_id: 7, id: 12, name: "reporting" })).toBe("7:12:reporting");
    expect(targetName({ project_id: null, id: 2, name: "shared" })).toBe("global:2:shared");
  });
});

describe("SQL analysis request contract", () => {
  it("sends selected targets and enough time for the server-side timeout", () => {
    expect(buildSqlTestRequest("exec", ["7:12:reporting"], { sql: "SELECT 1" }, 30)).toEqual({
      path: "/sql-test/exec",
      body: {
        dbms_list: ["7:12:reporting"],
        sql: "SELECT 1",
        options: { timeout_seconds: 30, json_output: true },
      },
      timeoutMs: 42000,
    });
  });

  it("rejects a run without a selected database", () => {
    expect(() => buildSqlTestRequest("bench", [], { bench_config: {} })).toThrow("至少选择");
  });
});