/**
 * P1 验收截图（UI-18 补充）—— 仿 _shoot_glass.mjs。
 *   - dashboard glass/solid × 明暗 4 张：指标区玻璃卡网格 + 顶光/rim + 大屏数字（后端空时也可见卡片与 ButtonGroup 分档）
 *   - records 上拦 API 回一张 passed 行 × 明暗 2 张：StatusBadge 药丸 + 状态圆点
 *
 * 先起 `npm run dev`（3066），再 `node _shoot_p1.mjs`。
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";

const URL = "http://localhost:3066";
const OUT = "./shots_glass";

function seed({ theme, material, scheme }) {
  return `(function(){try{
    localStorage.setItem('atp_token','fake-dev-token');
    localStorage.setItem('atp_user',JSON.stringify({id:1,username:'admin',nickname:'Admin',roles:[],permissions:['*']}));
    localStorage.setItem('theme','${theme}');
    localStorage.setItem('material','${material}');
    localStorage.setItem('material-touched','1');
    ${scheme ? `localStorage.setItem('color-scheme','${scheme}');` : ""}
  }catch(e){}})();`;
}

async function shoot(ctx, name, path, { route, hoverSelector } = {}) {
  const page = await ctx.newPage();
  if (route) await ctx.route(...route);
  await page.goto(`${URL}${path}`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForSelector("[data-app-shell]", { timeout: 60000 });
  await page.waitForTimeout(2000);
  if (hoverSelector) {
    const el = await page.$(hoverSelector);
    if (el) await el.hover();
    await page.waitForTimeout(600);
  }
  await page.screenshot({ path: `${OUT}/${name}.png`, fullPage: true });
  console.log("shot:", name);
  await page.close();
}

(async () => {
  mkdirSync(OUT, { recursive: true });
  const browser = await chromium.launch();

  // dashboard 指标区大屏感：明暗 × glass/solid = 4
  for (const theme of ["light", "dark"]) {
    for (const material of ["glass", "solid"]) {
      const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 });
      await ctx.addInitScript(seed({ theme, material }));
      await shoot(ctx, `p1-dashboard-${theme}-${material}`, "/dashboard");
      await ctx.close();
    }
  }

  // StatusBadge 药丸 + 状态圆点：明暗 × glass = 2（solid 档同款，不重复拍）
  for (const theme of ["light", "dark"]) {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 });
    await ctx.addInitScript(seed({ theme, material: "glass" }));
    await ctx.route("**/api/v1/execution/records", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify([
          { id: 1, name: "冒烟测试", target_type: "suite", status: "passed", total: 10, passed: 10, failed: 0, skipped: 0, duration_ms: 1234, triggered_by: "admin", created_at: "2026-08-04T10:00:00Z" },
          { id: 2, name: "回归集", target_type: "suite", status: "failed", total: 10, passed: 8, failed: 2, skipped: 0, duration_ms: 2345, triggered_by: "ci", created_at: "2026-08-04T11:00:00Z" },
          { id: 3, name: "巡检", target_type: "case", status: "running", total: 10, passed: 3, failed: 0, skipped: 0, duration_ms: 567, triggered_by: "admin", created_at: "2026-08-04T12:00:00Z" },
        ]),
      }),
    );
    await shoot(ctx, `p1-badge-${theme}`, "/execution/records");
    await ctx.close();
  }

  await browser.close();
  console.log("DONE ->", OUT);
})().catch((e) => {
  console.error("ERR", e.message);
  process.exit(1);
});
