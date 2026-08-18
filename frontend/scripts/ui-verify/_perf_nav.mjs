/**
 * 菜单切换性能实测：模拟真人点侧栏 → 记录「点击 → 内容出现」耗时。
 * 冷/热两轮对比，用来区分 dev 按需编译 vs 运行时渲染开销。
 * 用法：node scripts/ui-verify/_perf_nav.mjs
 */
import { chromium } from "playwright-core";

const URL = process.env.PERF_URL || "http://localhost:3066";
const API = "http://127.0.0.1:3088";

const ROUTES = [
  "/dashboard",
  "/project/list",
  "/project/environments",
  "/design/apis",
  "/design/cases",
  "/design/suites",
  "/execution/records",
  "/execution/reports",
  "/system/menus",
  "/system/users",
];

async function login() {
  const r = await fetch(`${API}/api/v1/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username: "admin", password: "admin123" }),
  });
  const j = await r.json();
  return j.access_token;
}

(async () => {
  const token = await login();
  const browser = await chromium.launch({
    channel: "chrome",
    args: ["--disable-blink-features=AutomationControlled"],
  });
  const ctx = await browser.newContext({ viewport: { width: 1600, height: 950 } });
  await ctx.addInitScript(`(function(){try{
    localStorage.setItem('atp_token', ${JSON.stringify(token)});
    localStorage.setItem('atp_user', JSON.stringify({id:1,username:'admin',nickname:'Admin',roles:['admin'],permissions:['*']}));
  }catch(e){}})();`);

  const page = await ctx.newPage();

  // 统计每次导航期间的网络请求数与最慢请求
  let reqs = [];
  page.on("requestfinished", async (req) => {
    try {
      // Playwright 的 timing()：startTime 是绝对 epoch 毫秒，其余字段（含
      // responseEnd）已经是相对 startTime 的偏移，所以耗时直接取 responseEnd，
      // 不能再减 startTime（会得到巨大的负数）。拿不到时为 -1。
      const t = req.timing();
      reqs.push({ url: req.url(), dur: t.responseEnd >= 0 ? t.responseEnd : 0 });
    } catch {}
  });

  await page.goto(`${URL}/dashboard`, { waitUntil: "load", timeout: 120000 });
  await page.waitForSelector("[data-app-shell]", { timeout: 120000 });
  await page.waitForTimeout(2500);

  async function pass(label) {
    console.log(`\n===== ${label} =====`);
    const rows = [];
    for (const route of ROUTES) {
      const link = page.locator(`aside a[href="${route}"]`).first();
      if (!(await link.count())) {
        // 折叠分组：先展开父组
        const seg = route.split("/")[1];
        const btn = page.locator("aside button").filter({ hasText: /.+/ });
        const n = await btn.count();
        for (let i = 0; i < n; i++) {
          await btn.nth(i).click().catch(() => {});
          if (await page.locator(`aside a[href="${route}"]`).count()) break;
        }
      }
      const l2 = page.locator(`aside a[href="${route}"]`).first();
      if (!(await l2.count())) {
        console.log(`${route.padEnd(26)} 侧栏无此链接，跳过`);
        continue;
      }

      reqs = [];
      const t0 = Date.now();
      await l2.click();

      // 1) URL 变化（Next 开始导航）
      await page.waitForFunction(
        (r) => location.pathname === r,
        route,
        { timeout: 120000 }
      );
      const tUrl = Date.now() - t0;

      // 2) 骨架屏消失 / 真实内容出现
      await page
        .waitForFunction(
          () => {
            const c = document.querySelector("[data-content]");
            if (!c) return false;
            const pulses = c.querySelectorAll(".animate-pulse").length;
            return pulses === 0 && c.textContent.trim().length > 20;
          },
          null,
          { timeout: 120000 }
        )
        .catch(() => {});
      const tContent = Date.now() - t0;

      await page.waitForTimeout(400);
      const slow = reqs.sort((a, b) => b.dur - a.dur).slice(0, 3);
      rows.push({ route, tUrl, tContent, n: reqs.length, slow });
      console.log(
        `${route.padEnd(26)} URL变化 ${String(tUrl).padStart(5)}ms | 内容出现 ${String(
          tContent
        ).padStart(5)}ms | 请求 ${reqs.length} 条` +
          (slow[0]
            ? ` | 最慢 ${Math.round(slow[0].dur)}ms ${slow[0].url.replace(URL, "").slice(0, 70)}`
            : "")
      );
    }
    return rows;
  }

  const cold = await pass("第 1 轮（冷：dev 首次按需编译）");
  const warm = await pass("第 2 轮（热：已编译，纯运行时开销）");

  console.log("\n===== 汇总（内容出现耗时） =====");
  console.log("路由".padEnd(26) + "  冷      热     差值(=编译)");
  for (const c of cold) {
    const w = warm.find((x) => x.route === c.route);
    if (!w) continue;
    console.log(
      `${c.route.padEnd(26)} ${String(c.tContent).padStart(5)}ms ${String(
        w.tContent
      ).padStart(5)}ms  ${String(c.tContent - w.tContent).padStart(5)}ms`
    );
  }

  await browser.close();
})();
