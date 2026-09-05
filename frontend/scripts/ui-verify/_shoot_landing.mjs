/**
 * 门面页取证截图（人工验收用，不做断言——断言在 `_verify_landing.mjs`）。
 *
 * 拍这几件事，明暗两档各一遍：
 *   1. 视频 4 个时刻（reduced-motion 锁住动效再 seek，所以每张都可复现）
 *   2. 登录盒子展开态
 *   3. 窄屏 390×844（含盒子展开）
 *   4. 无视频兜底（把 src 摘掉，看纯底色下版式还成不成立）
 *
 * 明暗档走 `localStorage.theme` + 上下文的 `colorScheme`，与 `layout.tsx` 的防闪脚本
 * 同一个入口，所以截到的是首屏真实态，不是 hydration 之后被 JS 改出来的样子。
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { seedScript } from "./_auth.mjs";

const URL = "http://localhost:3066/login";
const OUT = "./shots_landing";
const TIMES = [0, 2, 4, 6];
const THEMES = ["light", "dark"];

async function fresh(browser, { theme = "light", viewport } = {}) {
  const ctx = await browser.newContext({
    viewport: viewport ?? { width: 1440, height: 900 },
    colorScheme: theme,
    reducedMotion: "reduce",
  });
  await ctx.addInitScript(
    seedScript({ anonymous: true, theme, material: "solid", scheme: "art-design" }),
  );
  const page = await ctx.newPage();
  await page.goto(URL, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForSelector("[data-landing-cta]", { timeout: 60000 });
  await page
    .waitForFunction(() => (document.querySelector("[data-landing-video]")?.readyState ?? 0) >= 2, {
      timeout: 20000,
    })
    .catch(() => console.log("  (视频没解码出来，这张是纯底色版)"));
  return { ctx, page };
}

async function seek(page, t) {
  await page.evaluate(async (time) => {
    const v = document.querySelector("[data-landing-video]");
    if (!v || !Number.isFinite(v.duration)) return;
    await new Promise((res) => {
      v.addEventListener("seeked", () => res(), { once: true });
      v.currentTime = Math.min(time, Math.max(0, v.duration - 0.1));
      setTimeout(res, 2000);
    });
  }, t);
  await page.waitForTimeout(200);
}

/** 开盒子。等的是 `[data-landing-box]` 而不是表单：盒子是那层模态卡本身。 */
async function openBox(page) {
  await page.click("[data-landing-cta]");
  await page.waitForSelector("[data-landing-box]");
  await page.waitForTimeout(300);
}

mkdirSync(OUT, { recursive: true });
const browser = await chromium.launch();

for (const theme of THEMES) {
  {
    const { ctx, page } = await fresh(browser, { theme });
    for (const t of TIMES) {
      await seek(page, t);
      await page.screenshot({ path: `${OUT}/landing-${theme}-t${t}s.png` });
      console.log(`shot: landing-${theme}-t${t}s`);
    }
    await ctx.close();
  }

  {
    const { ctx, page } = await fresh(browser, { theme });
    await seek(page, 4);
    await openBox(page);
    await page.screenshot({ path: `${OUT}/landing-${theme}-box.png` });
    console.log(`shot: landing-${theme}-box`);
    await ctx.close();
  }

  {
    const { ctx, page } = await fresh(browser, { theme, viewport: { width: 390, height: 844 } });
    await seek(page, 4);
    await page.screenshot({ path: `${OUT}/landing-${theme}-390.png` });
    await openBox(page);
    await page.screenshot({ path: `${OUT}/landing-${theme}-390-box.png` });
    console.log(`shot: landing-${theme}-390 / -390-box`);
    await ctx.close();
  }

  {
    // 兜底：CDN 取不到时页面必须仍然是一块完整的纯底色板 + 可用的登录入口
    const { ctx, page } = await fresh(browser, { theme });
    await page.evaluate(() => document.querySelector("[data-landing-video]")?.removeAttribute("src"));
    await page.waitForTimeout(400);
    await page.screenshot({ path: `${OUT}/landing-${theme}-no-video.png` });
    console.log(`shot: landing-${theme}-no-video`);
    await ctx.close();
  }
}

await browser.close();
console.log("DONE ->", OUT);
