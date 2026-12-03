import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { resolve } from "node:path";
import { seedScript } from "./_auth.mjs";

const PAGE_URL = "http://localhost:3066/login";
const OUT = resolve(process.env.UI_SHOTS_DIR || "/opt/Prism/ai/tmp/prism-homepage-shots");
if (!OUT.startsWith("/opt/Prism/ai/")) {
  throw new Error("UI_SHOTS_DIR must remain under /opt/Prism/ai/ to keep generated screenshots out of the project tree.");
}
const THEMES = ["light", "dark"];

async function fresh(browser, { theme = "light", viewport } = {}) {
  const context = await browser.newContext({
    viewport: viewport ?? { width: 1440, height: 900 },
    colorScheme: theme,
    reducedMotion: "reduce",
  });
  await context.addInitScript(seedScript({ anonymous: true, theme, material: "solid", scheme: "art-design" }));
  const page = await context.newPage();
  await page.goto(PAGE_URL, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForSelector("[data-landing-cta]", { timeout: 60000 });
  return { context, page };
}

mkdirSync(OUT, { recursive: true });
const browser = await chromium.launch();

for (const theme of THEMES) {
  const { context, page } = await fresh(browser, { theme });
  await page.screenshot({ path: `${OUT}/homepage-${theme}-full.png`, fullPage: true });
  await page.click("[data-landing-cta]");
  await page.waitForSelector("[data-landing-box]");
  await page.screenshot({ path: `${OUT}/homepage-${theme}-login.png` });
  console.log(`captured ${theme} desktop full page and login dialog`);
  await context.close();

  const mobile = await fresh(browser, { theme, viewport: { width: 390, height: 844 } });
  await mobile.page.screenshot({ path: `${OUT}/homepage-${theme}-mobile-full.png`, fullPage: true });
  await mobile.page.click("[data-landing-cta]");
  await mobile.page.waitForSelector("[data-landing-box]");
  await mobile.page.screenshot({ path: `${OUT}/homepage-${theme}-mobile-login.png` });
  console.log(`captured ${theme} mobile full page and login dialog`);
  await mobile.context.close();
}

await browser.close();
console.log("DONE ->", OUT);
