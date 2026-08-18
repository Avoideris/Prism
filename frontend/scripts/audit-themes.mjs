// USAGE: node scripts/audit-themes.mjs
// 登录后访问 /dashboard，遍历 8 套配色 × 明/暗，截图 + 抓实际渲染颜色，
// 定位"切配色后背景变白、字看不见"的真因（查实际 DOM 渲染色，而非 token 理论值）。
import { chromium } from "playwright-core";

const SCHEMES = [
  "art-design", "antd-pro", "indigo", "emerald",
  "coral", "ink", "corporate", "frost",
];
const SHOT_DIR = ".theme-shots";

const browser = await chromium.launch({ headless: true });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
const page = await ctx.newPage();
page.on("console", (m) => { if (m.type() === "error") console.log("PAGE-ERR:", m.text()); });

await page.goto("http://localhost:3066/login", { waitUntil: "networkidle" });
await page.fill('input[type="text"]', "admin");
await page.fill('input[type="password"]', "admin123");
await page.click('button[type="submit"]');
await page.waitForURL("**/dashboard", { waitUntil: "networkidle" });
await page.waitForTimeout(1500);

for (const sc of SCHEMES) {
  for (const mode of ["light", "dark"]) {
    await page.evaluate(
      ({ sc, mode }) => {
        localStorage.setItem("color-scheme", sc);
        localStorage.setItem("theme", mode);
        localStorage.removeItem("material-touched");
      },
      { sc, mode },
    );
    await page.reload({ waitUntil: "networkidle" });
    await page.waitForTimeout(1500);

    const path = `${SHOT_DIR}/${sc}__${mode}.png`;
    await page.screenshot({ path, fullPage: false });

    // 抓实际渲染色：侧栏底/字、内容区底/正文、内容区卡片底/卡内字
    const probe = await page.evaluate(() => {
      const pick = (sel) => {
        const el = document.querySelector(sel);
        if (!el) return { sel, missing: true };
        const cs = getComputedStyle(el);
        return {
          sel,
          bg: cs.backgroundColor,
          color: cs.color,
          bgImage: cs.backgroundImage.slice(0, 60),
        };
      };
      return {
        root: {
          "data-color-scheme": document.documentElement.getAttribute("data-color-scheme"),
          "data-material": document.documentElement.getAttribute("data-material"),
          hasDark: document.documentElement.classList.contains("dark"),
          "--background": getComputedStyle(document.documentElement).getPropertyValue("--background").trim(),
          "--foreground": getComputedStyle(document.documentElement).getPropertyValue("--foreground").trim(),
          "--card": getComputedStyle(document.documentElement).getPropertyValue("--card").trim(),
          "--primary": getComputedStyle(document.documentElement).getPropertyValue("--primary").trim(),
          "--shell-bg": getComputedStyle(document.documentElement).getPropertyValue("--shell-bg").trim(),
        },
        aside: pick("[data-shell-deep]"),
        main: pick("main"),
        content: pick("main [data-content]"),
        pageHeader: pick("main h1"),
        // 内容区第一个可见段落/正文文字
        bodyText: pick("main h1 + p, main [data-content] p"),
        // 一个 Card 面板
        card: pick("[data-surface='panel']"),
        cardText: pick("[data-surface='panel'] span, [data-surface='panel'] p, [data-surface='panel'] div"),
        primaryButton: pick("button.bg-primary, button[class*='bg-primary']"),
      };
    });
    console.log(`[${sc}/${mode}]`, JSON.stringify(probe));
  }
}
await browser.close();
console.log("DONE");
