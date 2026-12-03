import { describe, expect, it } from "vitest";
import { apiErrorMessage, loginRedirectUrl, safeNext } from "./api";

describe("apiErrorMessage", () => {
  it("读取平台统一响应的 message", () => {
    expect(apiErrorMessage({ message: "项目不存在" })).toBe("项目不存在");
  });

  it("读取 FastAPI HTTPException 的 detail", () => {
    expect(apiErrorMessage({ detail: "无权限访问" })).toBe("无权限访问");
  });

  it("读取 FastAPI 校验错误数组里的 msg", () => {
    expect(apiErrorMessage({ detail: [{ msg: "Field required" }] })).toBe(
      "Field required",
    );
  });

  it("没有可读错误时使用 fallback", () => {
    expect(apiErrorMessage({}, "保存失败")).toBe("保存失败");
  });
});


describe("safeNext", () => {
  it("保留站内路径、查询参数和锚点", () => {
    const target = "/execution/records?record_id=24&tab=logs#latest";
    expect(safeNext(target)).toBe(target);
  });

  it.each([null, "https://example.invalid", "//example.invalid", "/\\example.invalid", "/\t/example.invalid"])(
    "拒绝不安全的回跳地址 %s",
    (target) => expect(safeNext(target)).toBeNull(),
  );
});

describe("loginRedirectUrl", () => {
  it("保留当前路径和查询参数", () => {
    expect(loginRedirectUrl("/execution/records", "?record_id=24&tab=logs")).toBe(
      "/login?next=%2Fexecution%2Frecords%3Frecord_id%3D24%26tab%3Dlogs"
    );
  });
});
