import { describe, it, expect } from "vitest";
import { SCHEMES, DEFAULT_SCHEME, getScheme, resolveMaterial } from "./themes";

describe("默认配色", () => {
  // 新用户默认使用 Daidai + solid；用户已有持久化配色仍优先。
  it("新用户首访使用 Daidai 近白底蓝色实色主题", () => {
    expect(DEFAULT_SCHEME).toBe("daidai");
    expect(resolveMaterial(null, DEFAULT_SCHEME)).toBe("solid");
  });
});

describe("Daidai 方案", () => {
  it("使用近白中性背景、蓝色主操作、浅灰细描边与双主题色板", () => {
    const daidai = getScheme("daidai");
    expect(daidai.name).toBe("呆呆");
    expect(daidai.defaultMaterial).toBe("solid");
    expect(daidai.tokens.light.background).toBe("210.0 20.0% 98.0%");
    expect(daidai.tokens.light.primary).toBe("215.1 80.0% 51.0%");
    expect(daidai.tokens.light.border).toBe("214.0 20.0% 84.0%");
    expect(daidai.tokens.dark.background).toBe("240.0 6.1% 9.6%");
    expect(daidai.tokens.dark.primary).toBe("213.7 100.0% 65.1%");
    expect(daidai.tokens.dark.border).toBe("45.0 25.8% 87.8%");
  });
});

describe("Prism 方案", () => {
  it("使用设计规范指定的蓝灰背景与紫色强调色", () => {
    const prism = getScheme("prism");
    expect(prism.name).toBe("Prism");
    expect(prism.tokens.light.background).toBe("217.5 40.0% 96.1%");
    expect(prism.tokens.light.primary).toBe("261.8 61.6% 51.0%");
    expect(prism.tokens.dark.background).toBe("220.9 39.3% 11.0%");
    expect(prism.tokens.dark.primary).toBe("255.0 100.0% 82.0%");
    expect(prism.defaultMaterial).toBe("solid");
  });
});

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

  it("所有深色主题的主按钮颜色都不是近纯白", () => {
    for (const scheme of SCHEMES) {
      const lightness = Number(scheme.tokens.dark.primary.split(/\s+/)[2].replace("%", ""));
      expect(lightness, `${scheme.key} dark primary`).toBeLessThan(90);
    }
  });
});

describe("antd-pro 方案", () => {
  it("存在且为实色平面风(不声明 defaultMaterial)", () => {
    const s = SCHEMES.find((x) => x.key === "antd-pro");
    expect(s).toBeDefined();
    expect(s!.name).toBe("拂晓蓝");
    expect(s!.defaultMaterial).toBeUndefined();
  });

  it("明暗两档 token 键集合与 frost 一致,且均为合法 HSL", () => {
    const re = /^\d+(\.\d+)?\s+\d+(\.\d+)?%\s+\d+(\.\d+)?%$/;
    const ap = getScheme("antd-pro");
    const frostKeys = Object.keys(getScheme("frost").tokens.light).sort();
    expect(Object.keys(ap.tokens.light).sort()).toEqual(frostKeys);
    expect(Object.keys(ap.tokens.dark).sort()).toEqual(frostKeys);
    for (const mode of ["light", "dark"] as const) {
      for (const [k, v] of Object.entries(ap.tokens[mode])) {
        expect(re.test(v), `${mode}.${k} = "${v}"`).toBe(true);
      }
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
