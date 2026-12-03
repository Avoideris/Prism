import { describe, expect, it } from "vitest";
import {
  ACCENT_SWATCHES,
  BACKGROUND_EFFECTS,
  DEFAULT_APPEARANCE,
  RADIUS_MAX,
  RADIUS_MIN,
  accentForeground,
  clampRadius,
  deserializeAppearance,
  hexToHsl,
  normalizeAccent,
  scaleRadii,
  serializeAppearance,
} from "@/lib/appearance";

describe("normalizeAccent", () => {
  it("接受 6 位 hex 并小写", () => {
    expect(normalizeAccent("#7C3AED")).toBe("#7c3aed");
    expect(normalizeAccent("2563eb")).toBe("#2563eb");
  });
  it("拒绝非法输入", () => {
    expect(normalizeAccent("#12345")).toBeNull();
    expect(normalizeAccent("#gggggg")).toBeNull();
    expect(normalizeAccent("blue")).toBeNull();
    expect(normalizeAccent("#1234567")).toBeNull();
  });
});

describe("hexToHsl / accentForeground", () => {
  it("红/绿/蓝三原色映射正确", () => {
    expect(hexToHsl("#ff0000")).toBe("0 100% 50%");
    expect(hexToHsl("#00ff00")).toBe("120 100% 50%");
    expect(hexToHsl("#0000ff")).toBe("240 100% 50%");
  });
  it("灰度无饱和度", () => {
    expect(hexToHsl("#ffffff")).toBe("0 0% 100%");
    expect(hexToHsl("#000000")).toBe("0 0% 0%");
  });
  it("浅主色配深字、深主色配白字", () => {
    expect(accentForeground("#ffffff")).toBe("240 3.3% 11.8%");
    expect(accentForeground("#000000")).toBe("0 0% 100%");
    expect(accentForeground("#2563eb")).toBe("0 0% 100%");
  });
});

describe("clampRadius / scaleRadii", () => {
  it("越界被夹紧到 [0,28]", () => {
    expect(clampRadius(-5)).toBe(RADIUS_MIN);
    expect(clampRadius(99)).toBe(RADIUS_MAX);
    expect(clampRadius(11.6)).toBe(12);
  });
  it("scaleRadii 覆盖全部 6 个半径变量", () => {
    expect(scaleRadii(20)).toEqual({
      "radius-xs": "9px",
      "radius-sm": "12px",
      "radius-md": "20px",
      "radius-lg": "21px",
      "radius-xl": "24px",
      radius: "20px",
    });
  });
});

describe("serialize / deserialize", () => {
  it("往返一致", () => {
    const state = {
      accent: "#7c3aed",
      background: "aurora" as const,
      radius: 16,
    };
    expect(deserializeAppearance(serializeAppearance(state))).toEqual(state);
  });
  it("非法 JSON / 字段被整体拒绝", () => {
    expect(deserializeAppearance("{not json")).toBeNull();
    expect(deserializeAppearance(JSON.stringify({ version: 2 }))).toBeNull();
    expect(
      deserializeAppearance(
        JSON.stringify({ version: 1, accent: "#xyz", background: "theme" }),
      ),
    ).toBeNull();
    expect(
      deserializeAppearance(JSON.stringify({ version: 1, background: "bogus" })),
    ).toBeNull();
    expect(
      deserializeAppearance(
        JSON.stringify({ version: 1, background: "theme", radius: "big" }),
      ),
    ).toBeNull();
  });
  it("默认态可往返", () => {
    expect(
      deserializeAppearance(serializeAppearance(DEFAULT_APPEARANCE)),
    ).toEqual(DEFAULT_APPEARANCE);
  });
});

describe("常量契约", () => {
  it("ACCENT_SWATCHES 为 8 个合法 hex", () => {
    expect(ACCENT_SWATCHES).toHaveLength(8);
    for (const c of ACCENT_SWATCHES) expect(normalizeAccent(c)).toBe(c);
  });
  it("BACKGROUND_EFFECTS 含 4 项且 value 唯一", () => {
    expect(BACKGROUND_EFFECTS).toHaveLength(4);
    const values = BACKGROUND_EFFECTS.map((b) => b.value);
    expect(new Set(values).size).toBe(values.length);
  });
});
