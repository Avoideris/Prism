/** urlFilters 的纯函数部分：URL query ⇄ 草稿的往返。hook 本体是薄胶（node 环境单测不到）。 */
import { describe, expect, it } from "vitest";

import { draftFromSearch, hasAnyValue } from "./urlFilters";

const EMPTY = { status: "", name: "", startLocal: "" };

describe("draftFromSearch", () => {
  it("按空草稿的键恢复，缺省键保持空串", () => {
    expect(draftFromSearch("?status=passed", EMPTY)).toEqual({
      status: "passed",
      name: "",
      startLocal: "",
    });
  });

  it("不认 URL 上多出来的键（键集合以 emptyDraft 为准）", () => {
    expect(draftFromSearch("?status=passed&evil=1", EMPTY)).toEqual({
      status: "passed",
      name: "",
      startLocal: "",
    });
  });

  it("空串值按没传处理（与 readParam 的口径一致）", () => {
    expect(draftFromSearch("?status=", EMPTY)).toEqual(EMPTY);
  });

  it("空 search / 无问号都能吃", () => {
    expect(draftFromSearch("", EMPTY)).toEqual(EMPTY);
    expect(draftFromSearch("name=x", EMPTY)).toEqual({ ...EMPTY, name: "x" });
  });

  it("值是 URL 解码后的（空格、斜杠原样回来）", () => {
    expect(draftFromSearch("?name=%2Fapi%2Fv1%20x", EMPTY).name).toBe("/api/v1 x");
  });
});

describe("hasAnyValue", () => {
  it("全空（含纯空白）→ false；任一非空 → true", () => {
    expect(hasAnyValue(EMPTY)).toBe(false);
    expect(hasAnyValue({ ...EMPTY, name: "  " })).toBe(false);
    expect(hasAnyValue({ ...EMPTY, name: "x" })).toBe(true);
  });
});
