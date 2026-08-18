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
