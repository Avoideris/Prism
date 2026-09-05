import { describe, expect, it } from "vitest";
import { apiErrorMessage } from "./api";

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
