import { chromium } from "playwright-core";
const URL = "http://localhost:3000";
const OUT = "C:/Users/LH/AppData/Local/Temp/shots_full";
const PAGES = [
  ["dashboard", "/dashboard"],
  ["knowledge", "/ai/knowledge"],
  ["suites", "/design/suites"],
  ["chat", "/ai/chat"],
  ["login", "/login"],
];
async function shoot(ctx, name, path) {
  const page = await ctx.newPage();
  if (name !== "login") {
    await page.addInitScript(() => {
      try { localStorage.setItem("token","fake-dev-token"); localStorage.setItem("user",JSON.stringify({username:"admin",nickname:"Admin"})); } catch(e){}
    });
  }
  await page.goto(`${URL}${path}`, { waitUntil: "domcontentloaded", timeout: 30000 });
  await page.waitForTimeout(1400);
  await page.screenshot({ path: `${OUT}/${name}.png`, fullPage: true });
  console.log("shot:", name);
  await page.close();
}
(async () => {
  const browser = await chromium.launch();
  for (const theme of ["light","dark"]) {
    const ctx = await browser.newContext({ viewport:{width:1440,height:900}, deviceScaleFactor:1 });
    if (theme === "dark") {
      await ctx.addInitScript(() => { try { document.documentElement.classList.add("dark"); localStorage.setItem("theme","dark"); } catch(e){} });
    } else {
      await ctx.addInitScript(() => { try { localStorage.setItem("theme","light"); } catch(e){} });
    }
    for (const [name, path] of PAGES) await shoot(ctx, `${name}-${theme}`, path);
    await ctx.close();
  }
  await browser.close();
  console.log("DONE");
})().catch(e => { console.error("ERR", e.message); process.exit(1); });
