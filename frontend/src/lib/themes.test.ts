import { describe, it, expect } from "vitest";
import { SCHEMES, getScheme, resolveMaterial } from "./themes";

describe("frost 方案", () => {
  it("存在且默认材质为 glass", () => {
    const frost = SCHEMES.find((s) => s.key === "frost");
    expect(frost).toBeDefined();
    expect(frost!.name).toBe("简白");
    expect(frost!.defaultMaterial).toBe("glass");
  });

  it("明暗两档的 token 键集合与其他方案一致", () => {
    const frost = getScheme("frost");
    const indigoKeys = Object.keys(getScheme("indigo").tokens.light).sort();
    expect(Object.keys(frost.tokens.light).sort()).toEqual(indigoKeys);
    expect(Object.keys(frost.tokens.dark).sort()).toEqual(indigoKeys);
  });

  it("每个 token 都是合法的 HSL 三元组字符串", () => {
    const re = /^\d+(\.\d+)?\s+\d+(\.\d+)?%\s+\d+(\.\d+)?%$/;
    const frost = getScheme("frost");
    for (const mode of ["light", "dark"] as const) {
      const tokens = frost.tokens[mode];
      for (const [k, v] of Object.entries(tokens)) {
        expect(re.test(v), `${mode}.${k} = "${v}"`).toBe(true);
      }
    }
  });
});

describe("其他方案不受影响", () => {
  it("既有 5 套方案都不声明 defaultMaterial", () => {
    for (const key of ["indigo", "emerald", "coral", "ink", "corporate"] as const) {
      expect(getScheme(key).defaultMaterial).toBeUndefined();
    }
  });
});

describe("resolveMaterial", () => {
  it("localStorage 有值时优先用它", () => {
    expect(resolveMaterial("glass", "corporate")).toBe("glass");
    expect(resolveMaterial("solid", "frost")).toBe("solid");
  });

  it("localStorage 为空时回落到色板的 defaultMaterial", () => {
    expect(resolveMaterial(null, "frost")).toBe("glass");
    expect(resolveMaterial(null, "corporate")).toBe("solid");
  });

  it("localStorage 是非法值时视同为空", () => {
    expect(resolveMaterial("bogus", "frost")).toBe("glass");
    expect(resolveMaterial("", "corporate")).toBe("solid");
  });
});
