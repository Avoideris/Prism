import { describe, expect, it } from "vitest";
import {
  parseBody,
  parseExtractors,
  parseKV,
  parsePrecondition,
  serializeBody,
  serializeExtractors,
  serializeKV,
  serializePrecondition,
} from "./model";
import { EXTRACT_SOURCES } from "@/components/case-editor/types";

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

/**
 * 提取器（§5.35）只存在接口资产上，所以这对函数是它唯一的存取口径。
 *
 * 锁的是"存进去的和取出来的是同一回事"：source 缺省不能在前端补成 body（后端 _extract
 * 已有这个默认值，补第二遍就是两处默认），空行不能进库，脏数据不能把弹窗打白。
 */
describe("提取器往返", () => {
  it("七种来源都能原样回写", () => {
    const rows = EXTRACT_SOURCES.map((source, i) => ({
      name: `v${i}`,
      source: source.value,
      expr: source.needsExpr ? "$.a" : "",
      scope: "global" as const,
    }));

    expect(parseExtractors(serializeExtractors(rows))).toEqual(rows);
  });

  it("老数据（只有 name/expr）不在前端补 source", () => {
    const rows = parseExtractors('[{"name":"token","expr":"$.data.token"}]');

    expect(rows).toEqual([
      { name: "token", source: undefined, expr: "$.data.token", scope: "global" },
    ]);
  });

  it("空数组与空行写 null", () => {
    expect(serializeExtractors([])).toBeNull();
    expect(serializeExtractors([{ name: "  ", expr: "", scope: "temp" }])).toBeNull();
  });

  it("脏数据降级为空表而不是抛错", () => {
    expect(parseExtractors("{坏数据")).toEqual([]);
    expect(parseExtractors('"not-an-array"')).toEqual([]);
    expect(parseExtractors("[null,1]")).toEqual([]);
    expect(parseExtractors(null)).toEqual([]);
  });

  it("每种来源都有可照着写的提示", () => {
    for (const source of EXTRACT_SOURCES) {
      expect(source.hint.trim()).not.toBe("");
      // 需要表达式的来源必须给占位符，否则界面上只有一个空框
      if (source.needsExpr) expect(source.placeholder?.trim()).toBeTruthy();
    }
  });
});
