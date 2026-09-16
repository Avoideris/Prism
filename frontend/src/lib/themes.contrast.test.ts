import { describe, it, expect } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { SCHEMES, DEFAULT_SCHEME } from "./themes";

/**
 * UI-12 对比度契约（静态层）。
 *
 * 为什么静态层不能省：浏览器门禁 `scripts/ui-verify/_verify_contrast.mjs` 只渲染
 * **默认方案**（`DEFAULT_SCHEME`），其余 7 套方案根本没有渲染取样。2026-09-15 实测
 * 就发现 antd-pro / emerald 两套的浅色次级文字在**自身基础面**上只有 4.35 / 4.08:1
 * —— 门禁全绿，缺陷照旧。这里按 token 直接算，把 8 套方案 × 明暗两档全覆盖。
 *
 * 分工：
 *  - 本文件：**可静态判定**的配对（文字 token vs 面 token），全方案覆盖；
 *  - 浏览器门禁：**合成后**的真实底色（玻璃是 backdrop-filter 合成层，
 *    `getComputedStyle` 取不到真实底色，只能截图取样）——这一层静态算不出来，
 *    所以别在这里给玻璃编一个"损耗系数"去假装覆盖它。
 */

// ==================== WCAG 2.1 ====================
const srgbToLinear = (c: number) => {
  const v = c / 255;
  return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
};
const luminance = ([r, g, b]: number[]) =>
  0.2126 * srgbToLinear(r) + 0.7152 * srgbToLinear(g) + 0.0722 * srgbToLinear(b);
const contrast = (a: number[], b: number[]) => {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
};

/** "221 12% 40%" → rgb 三元组，与浏览器 hsl() 同算法 */
function hslToRgb(token: string): [number, number, number] {
  const [h, s, l] = token.split(/\s+/).map((v) => parseFloat(v));
  const ss = s / 100;
  const ll = l / 100;
  const c = (1 - Math.abs(2 * ll - 1)) * ss;
  const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
  const m = ll - c / 2;
  let rgb: number[];
  if (h < 60) rgb = [c, x, 0];
  else if (h < 120) rgb = [x, c, 0];
  else if (h < 180) rgb = [0, c, x];
  else if (h < 240) rgb = [0, x, c];
  else if (h < 300) rgb = [x, 0, c];
  else rgb = [c, 0, x];
  return rgb.map((v) => Math.round((v + m) * 255)) as [number, number, number];
}

/** 正文级文字的门槛（WCAG 2.1 AA，非大字） */
const MIN_RATIO = 4.5;

/** 次级文字会落到的面：页面底 / 内容面 / 次级填充面 */
const SECONDARY_SURFACES = ["background", "card", "muted"] as const;

const fmt = (n: number) => n.toFixed(2);

describe("UI-12 调色板对比度契约", () => {
  it("次级文字（muted-foreground）在自身各面上都 ≥ 4.5:1", () => {
    const bad: string[] = [];
    for (const scheme of SCHEMES) {
      for (const mode of ["light", "dark"] as const) {
        const tokens = scheme.tokens[mode] as unknown as Record<string, string>;
        const fg = hslToRgb(tokens["muted-foreground"]);
        for (const surface of SECONDARY_SURFACES) {
          const bgToken = tokens[surface];
          if (!bgToken) continue;
          const r = contrast(fg, hslToRgb(bgToken));
          if (r < MIN_RATIO) {
            bad.push(
              `${scheme.key}/${mode}: muted-foreground "${tokens["muted-foreground"]}" ` +
                `on ${surface} "${bgToken}" = ${fmt(r)}:1`,
            );
          }
        }
      }
    }
    expect(bad, `以下配对低于 ${MIN_RATIO}:1：\n${bad.join("\n")}`).toEqual([]);
  });

  it("主文字与内容面文字都 ≥ 4.5:1", () => {
    const pairs = [
      ["foreground", "background"],
      ["card-foreground", "card"],
      ["popover-foreground", "popover"],
      ["elevated-foreground", "elevated"],
    ] as const;
    const bad: string[] = [];
    for (const scheme of SCHEMES) {
      for (const mode of ["light", "dark"] as const) {
        const tokens = scheme.tokens[mode] as unknown as Record<string, string>;
        for (const [fgKey, bgKey] of pairs) {
          const fgToken = tokens[fgKey];
          const bgToken = tokens[bgKey];
          if (!fgToken || !bgToken) continue;
          const r = contrast(hslToRgb(fgToken), hslToRgb(bgToken));
          if (r < MIN_RATIO) {
            bad.push(`${scheme.key}/${mode}: ${fgKey} "${fgToken}" on ${bgKey} "${bgToken}" = ${fmt(r)}:1`);
          }
        }
      }
    }
    expect(bad, `以下配对低于 ${MIN_RATIO}:1：\n${bad.join("\n")}`).toEqual([]);
  });

  it("默认方案是 art-design（门禁与本节契约的取样对象一致）", () => {
    expect(DEFAULT_SCHEME).toBe("art-design");
  });
});

describe("UI-12 首屏兜底与门禁同源", () => {
  const css = readFileSync(resolve(__dirname, "../app/globals.css"), "utf-8");

  /** 取第一个 `:root {` 块的声明体（编译期兜底：layout.tsx 注入 token 之前的窗口期） */
  function rootBlock(): string {
    const start = css.indexOf(":root {");
    expect(start, "globals.css 里找不到 :root 块").toBeGreaterThan(-1);
    let depth = 0;
    for (let i = css.indexOf("{", start); i < css.length; i++) {
      if (css[i] === "{") depth++;
      else if (css[i] === "}") {
        depth--;
        if (depth === 0) return css.slice(start, i + 1);
      }
    }
    throw new Error("globals.css 的 :root 块括号不闭合");
  }

  it("兜底次级文字在兜底各面上 ≥ 4.5:1", () => {
    const block = rootBlock();
    const read = (name: string) => {
      const m = block.match(new RegExp(`--${name}:\\s*([^;]+);`));
      return m ? m[1].trim() : null;
    };
    const fgToken = read("muted-foreground");
    expect(fgToken, "兜底块里没有 --muted-foreground").not.toBeNull();
    const bad: string[] = [];
    for (const surface of ["background", "card", "muted"] as const) {
      const bgToken = read(surface);
      if (!bgToken) continue;
      const r = contrast(hslToRgb(fgToken!), hslToRgb(bgToken));
      if (r < MIN_RATIO) bad.push(`:root --muted-foreground "${fgToken}" on --${surface} "${bgToken}" = ${fmt(r)}:1`);
    }
    expect(bad, `首屏兜底低于 ${MIN_RATIO}:1：\n${bad.join("\n")}`).toEqual([]);
  });

  it("门禁脚本不写死默认方案，且阈值与本契约一致", () => {
    const src = readFileSync(resolve(__dirname, "../../scripts/ui-verify/_verify_contrast.mjs"), "utf-8");
    // 写死默认方案 → 默认方案改名后门禁仍在测旧方案，全绿但测错对象
    expect(src, "门禁脚本不应写死方案名，应从 themes.ts 读").not.toContain('"art-design"');
    expect(src).toContain("DEFAULT_SCHEME_RE");
    // 把门槛从 4.5 悄悄调低是"把红改成绿"的常见手法，钉住它
    const m = src.match(/const MIN_RATIO = ([\d.]+);/);
    expect(m, "门禁脚本里找不到 MIN_RATIO").not.toBeNull();
    expect(Number(m![1])).toBe(MIN_RATIO);
    // 判定必须用未四舍五入的真值：拿 ratio（已 toFixed(2)）去比，4.495 会圆成 4.5 蒙混过关
    expect(src, "门禁判定应用 ratioRaw（未四舍五入），不能用已圆整的 ratio").toContain(
      "r.ratioRaw < MIN_RATIO",
    );
  });
});
