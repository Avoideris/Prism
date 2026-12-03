import { describe, it, expect } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const css = readFileSync(resolve(__dirname, "../app/globals.css"), "utf-8");

describe("glass CSS contracts (P2 UI-11/13/16)", () => {
  it("UI-11 dark glass uses translucent black, visible top rim, stronger glow", () => {
    expect(css).toMatch(/\.dark\[data-material="glass"\][\s\S]*?--glass-bg:\s*rgba\(8,\s*10,\s*14/);
    expect(css).toMatch(
      /\.dark\[data-material="glass"\][\s\S]*?--lift-top:\s*inset 0 1px 0 rgba\(255,\s*255,\s*255,\s*0\.16\)/,
    );
    expect(css).toMatch(/\.dark\[data-material="glass"\] \[data-app-shell\]::before[\s\S]*?0\.30/);
  });

  it("UI-13 three degrade channels are present and independent", () => {
    expect(css).toContain("@media (prefers-reduced-transparency: reduce)");
    expect(css).toContain('html[data-reduce-transparency="1"][data-material="glass"]');
    expect(css).toContain(
      "@supports not ((backdrop-filter: blur(1px)) or (-webkit-backdrop-filter: blur(1px)))",
    );
    expect(css).toContain("@media (prefers-reduced-motion: reduce)");

    const rt = css.split("@media (prefers-reduced-transparency: reduce)")[1].split("@supports")[0];
    expect(rt).toContain("backdrop-filter: none");
    expect(rt).toContain("box-shadow: var(--lift-top), var(--e1)");
    expect(rt).toContain("display: none");

    const supportsBody = css.split(
      "@supports not ((backdrop-filter: blur(1px)) or (-webkit-backdrop-filter: blur(1px)))",
    )[1];
    expect(supportsBody).toContain("backdrop-filter: none");
    // design: @supports keeps elevation shadows (no force to e1)
    expect(supportsBody).not.toContain("box-shadow: var(--lift-top), var(--e1)");
  });

  it("UI-16 blur fixed 40px, not transitioned; long-table rows use content-visibility", () => {
    expect(css).toMatch(/--glass-blur:\s*40px/);
    expect(css).toContain(
      "transition-property: box-shadow, background-color, border-color, color, opacity",
    );
    expect(css).not.toMatch(/transition:[^;]*backdrop-filter/);
    expect(css).toContain('[data-surface="data"] tbody tr');
    expect(css).toContain("content-visibility: auto");
  });
});

describe("UI-16 性能门禁脚本契约（_check_glass_p2.mjs）", () => {
  const gate = readFileSync(resolve(__dirname, "../../scripts/ui-verify/_check_glass_p2.mjs"), "utf-8");

  // 这条挂账（"45.7fps 未达标"）拖了几周，根因是判据本身不可靠，不是产品慢：
  // 单窗 fps 只是 `帧数 / 墙钟`，帧数被 vsync 封在 ~60，所以读到 44 意味着那一秒里
  // 有一次 >0.2s 的停顿。以下四条把"判据必须可靠"这件事钉住，防止改回单窗版本。
  it("fps 判据：多窗取能力值 + 对照组 + 环境受限兜底", () => {
    expect(gate, "应多窗测量（单窗会被一次停顿带偏）").toContain("WINDOWS = 3");
    expect(gate, "应有对照组（区分「产品慢」与「机器忙」）").toContain("controlFps");
    expect(gate, "环境供不上 50fps 时应退化为相对判据").toContain("envCanDo50");
    expect(gate, "绝对阈值仍是 50fps").toContain("fpsInfo.fps >= 50");
  });

  it("结构性判据：运行时行上无 backdrop-filter、且 content-visibility 真的生效", () => {
    // 实测（2026-09-15）：去掉 content-visibility、甚至给 1000 行都加 backdrop-filter，
    // rAF 帧率都还是 ~60 —— fps 判据对 UI-16 的两件事都不敏感，结构判据才是有效的那条。
    expect(gate, "行上不许有 backdrop-filter").toContain("rowBlur");
    expect(gate, "要断言运行时 content-visibility 真的生效").toContain("rowWithoutCv");
    expect(gate, "结构判据必须参与最终判定").toContain("structuralOk");
  });
});
