import { describe, it, expect } from "vitest";
import { materialOnSchemeChange } from "./material";

describe("materialOnSchemeChange", () => {
  it("用户未手动改过材质时，跟随目标色板的 defaultMaterial", () => {
    expect(
      materialOnSchemeChange({ touched: false, current: "solid", nextScheme: "frost" }),
    ).toBe("glass");
    expect(
      materialOnSchemeChange({ touched: false, current: "glass", nextScheme: "corporate" }),
    ).toBe("solid");
  });

  it("用户手动改过材质时，保持当前材质不被覆盖", () => {
    expect(
      materialOnSchemeChange({ touched: true, current: "solid", nextScheme: "frost" }),
    ).toBe("solid");
    expect(
      materialOnSchemeChange({ touched: true, current: "glass", nextScheme: "corporate" }),
    ).toBe("glass");
  });

  it("未声明 defaultMaterial 的色板一律回落 solid", () => {
    for (const key of ["indigo", "emerald", "coral", "ink"] as const) {
      expect(
        materialOnSchemeChange({ touched: false, current: "glass", nextScheme: key }),
      ).toBe("solid");
    }
  });
});
