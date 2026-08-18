/**
 * 拆解「第二次点同一菜单为什么快」在浏览器侧的缓存层次。
 * 对同一路由连续导航两次，完整记录每次导航期间发出的请求。
 * 用法：node scripts/ui-verify/_perf_cache_layers.mjs
 */
import { chromium } from "playwright-core";

const URL = process.env.PERF_URL || "http://localhost:3066";
const API = "http://127.0.0.1:3088";
const A = "/design/cases";
const B = "/execution/records";

async function login() {
  const r = await fetch(`${API}/api/v1/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username: "admin", password: "admin123" }),
  });
  return (await r.json()).access_token;
}

(async () => {
  const token = await login();
  const browser = await chromium.launch({ channel: "chrome" });
  const ctx = await browser.newContext({ viewport: { width: 1600, height: 950 } });
  await ctx.addInitScript(`(function(){try{
    localStorage.setItem('atp_token', ${JSON.stringify(token)});
    localStorage.setItem('atp_user', JSON.stringify({id:1,username:'admin',nickname:'Admin',roles:['admin'],permissions:['*']}));
  }catch(e){}})();`);
  const page = await ctx.newPage();

  let log = [];
  page.on("request", (r) => {
    const u = r.url().replace(URL, "");
    // 只关心 RSC 路由请求 与 业务 API，静态 chunk 单独归类
    if (u.includes("_rsc=")) log.push({ kind: "RSC路由数据", u: u.split("?")[0] });
    else if (u.startsWith("/api/")) log.push({ kind: "业务 API", u });
    else if (u.includes("/_next/static/chunks/app/")) log.push({ kind: "页面 JS chunk", u: u.split("/").slice(-2).join("/") });
  });
  page.on("response", (r) => {
    const u = r.url().replace(URL, "");
    if (u.includes("/_next/static/chunks/app/")) {
      const hit = log.find((x) => x.kind === "页面 JS chunk" && u.endsWith(x.u.split("/").pop()));
      if (hit) hit.from = r.fromServiceWorker() ? "sw" : `${r.status()}`;
    }
  });

  await page.goto(`${URL}/dashboard`, { waitUntil: "load", timeout: 180000 });
  await page.waitForSelector("[data-app-shell]", { timeout: 180000 });
  await page.waitForTimeout(3000);

  // 先把侧栏所有折叠分组展开，保证目标链接可点
  const groups = page.locator("aside button");
  for (let i = 0; i < (await groups.count()); i++) {
    await groups.nth(i).click({ timeout: 5000 }).catch(() => {});
    await page.waitForTimeout(120);
  }
  await page.waitForTimeout(500);

  async function nav(route, label) {
    log = [];
    const t0 = Date.now();
    await page.locator(`aside a[href="${route}"]`).first().click();
    await page.waitForFunction((r) => location.pathname === r, route, { timeout: 180000 });
    await page
      .waitForFunction(
        () => {
          const c = document.querySelector("[data-content]");
          return c && c.querySelectorAll(".animate-pulse").length === 0 && c.textContent.trim().length > 20;
        },
        null,
        { timeout: 180000 }
      )
      .catch(() => {});
    const ms = Date.now() - t0;
    await page.waitForTimeout(1200);
    console.log(`\n${label}  →  ${ms}ms`);
    if (!log.length) console.log("   （本次导航一个网络请求都没发）");
    for (const e of log) console.log(`   [${e.kind}] ${e.u}${e.from ? ` (${e.from})` : ""}`);
    return ms;
  }

  console.log("========== 同一路由连续两次导航 ==========");
  const a1 = await nav(A, `1) 首次进入 ${A}`);
  await nav(B, `   (中途去 ${B} 让 A 卸载)`);
  const a2 = await nav(A, `2) 再次进入 ${A}`);
  const a3 = await nav(B, `3) 再次进入 ${B}`);

  console.log(`\n========== 汇总 ==========`);
  console.log(`${A} 首次 ${a1}ms → 再次 ${a2}ms`);
  console.log(`${B} 再次 ${a3}ms`);

  await browser.close();
})();
