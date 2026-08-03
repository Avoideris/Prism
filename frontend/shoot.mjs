import { chromium } from "playwright-core";

const URL = "http://localhost:3000";
const OUT = "C:/Users/LH/AppData/Local/Temp/shots";

async function shoot(page, name) {
  await page.waitForTimeout(700);
  await page.screenshot({ path: `${OUT}/${name}.png`, fullPage: false });
  console.log("shot:", name);
}

(async () => {
  const browser = await chromium.launch();

  for (const theme of ["light", "dark"]) {
    const ctx = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      deviceScaleFactor: 1,
    });
    const page = await ctx.newPage();
    await page.addInitScript((t) => {
      try {
        localStorage.setItem("theme", t);
        localStorage.setItem("token", "fake-dev-token");
        localStorage.setItem("user", JSON.stringify({ username: "admin", nickname: "Admin" }));
        if (t === "dark") document.documentElement.classList.add("dark");
      } catch (e) {}
    }, theme);

    // dashboard — wait for the editorial structure (eyebrow), tolerating data-loading
    await page.goto(`${URL}/dashboard`, { waitUntil: "domcontentloaded", timeout: 20000 });
    await page.waitForSelector(".eyebrow", { timeout: 15000 }).catch(() => {});
    await page.waitForTimeout(1200);
    await shoot(page, `dashboard-${theme}`);

    // login (no auth gate, form renders after ready)
    await page.addInitScript((t) => { try { localStorage.removeItem("token"); } catch(e){} }, theme).catch(()=>{});
    await page.goto(`${URL}/login`, { waitUntil: "domcontentloaded", timeout: 20000 });
    await page.waitForSelector('input[type="password"]', { timeout: 12000 }).catch(() => {});
    await shoot(page, `login-${theme}`);

    // chat lg
    await page.goto(`${URL}/ai/chat`, { waitUntil: "domcontentloaded", timeout: 20000 });
    await page.waitForTimeout(1200).catch(()=>{});
    await shoot(page, `chat-lg-${theme}`);
    // chat sm — chip scroller
    await page.setViewportSize({ width: 640, height: 900 });
    await page.waitForTimeout(400);
    await shoot(page, `chat-sm-${theme}`);

    // suites lg + sm
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(`${URL}/design/suites`, { waitUntil: "domcontentloaded", timeout: 20000 });
    await page.waitForTimeout(1200).catch(()=>{});
    await shoot(page, `suites-lg-${theme}`);
    await page.setViewportSize({ width: 640, height: 900 });
    await page.waitForTimeout(400);
    await shoot(page, `suites-sm-${theme}`);

    // knowledge — hairline list
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(`${URL}/ai/knowledge`, { waitUntil: "domcontentloaded", timeout: 20000 });
    await page.waitForTimeout(1200).catch(()=>{});
    await shoot(page, `knowledge-lg-${theme}`);

    await ctx.close();
  }
  await browser.close();
  console.log("DONE");
})().catch((e) => { console.error("ERR", e.message); process.exit(1); });
