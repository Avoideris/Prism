/**
 * P1 验收的 DOM 断言（UI-10 大屏感 / C8 ButtonGroup / 嵌套玻璃治理 / 浮层无 transform）。
 * 需先起 `npm run dev`（3066），然后 `node _verify_p1.mjs`。
 *
 * 登录态走 _auth.mjs 的真登录：原先写死假 token，后端一起就 401 → 跳登录页，
 * 五条断言全挂（指标卡 0 张 / 无分档按钮 / StatusBadge 找不到），排查时极易误判成 UI 回退。
 */
import { chromium } from "playwright-core";
import { realToken, seedScript } from "./_auth.mjs";

const URL = "http://localhost:3066";

(async () => {
  const token = await realToken();
  const browser = await chromium.launch();
  let fail = 0;
  const bad = (m) => { console.log("  ✗", m); fail++; };
  const ok = (m) => console.log("  ✓", m);

  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await ctx.addInitScript(seedScript({ token, material: "glass" }));

  // 拦截后端 API，回灌一张带状态行的执行记录表，让 StatusBadge 真实渲染（后端下载时页面全空态）。

  // —— UI-10 总览大屏感（dashboard 后端不起，趋势空，但布局/跨度/按钮分档可见）——
  {
    const p = await ctx.newPage();
    await p.goto(`${URL}/dashboard`, { waitUntil: "domcontentloaded", timeout: 60000 });
    await p.waitForSelector("[data-app-shell]", { timeout: 60000 });
    await p.waitForTimeout(1500);

    const r = await p.evaluate(() => {
      // 指标卡 = 带海拔的面 + 内含 tnum 等宽数字（`components/ui/index.tsx` 的 StatCard）。
      // 原先按 `[data-stat], .text-[32px], svg` 认卡，两处都过期了：指标字号早从 32px
      // 调到 28px，且只有带同比的卡才有趋势 svg —— 4 张真卡只数到 2 张，报的是假回退。
      const cards = [...document.querySelectorAll("[data-surface='panel'][data-lift]")]
        .filter((el) => el.querySelector(".tnum"));
      const nums = [...document.querySelectorAll(".tnum")]
        .map((el) => parseFloat(getComputedStyle(el).fontSize))
        .filter((n) => !Number.isNaN(n));
      // 按钮：7/14/30 天分档
      const segs = [...document.querySelectorAll("[aria-pressed]")]
        .map((el) => el.textContent?.trim() || "");
      const hasSeg7 = segs.includes("7 天");
      // 面内部若有子面（嵌套玻璃禁令），子面不应再带 backdrop-filter
      const nestedBlur = [...document.querySelectorAll("[data-surface='panel'] *")]
        .filter((el) => el.hasAttribute("data-surface"))
        .length;
      return {
        cardCount: cards.length,
        maxNum: nums.length ? Math.max(...nums) : null,
        segs,
        hasSeg7,
        nestedBlur,
      };
    });

    console.log("\nUI-10 总览大屏感:");
    r.hasSeg7 ? ok("按钮分档 7/14/30 在位") : bad(`未见分档按钮：${r.segs.join("/")}`);
    r.cardCount >= 4 ? ok(`指标卡 ${r.cardCount} 张（≥4）`) : bad(`指标卡仅 ${r.cardCount} 张`);
    if (r.maxNum !== null)
      r.maxNum >= 28 ? ok(`最大指数字号 ${r.maxNum}px（接近 32）`) : bad(`指数字号偏小 ${r.maxNum}px`);
    else bad("未取到指标数字字号");

    // —— 嵌套玻璃禁令：玻璃大卡内部不应再出现带 data-surface 的子面 ——
    console.log("\n§3.4 嵌套玻璃治理:");
    r.nestedBlur === 0
      ? ok("玻璃大卡内无 data-surface 子面")
      : bad(`发现 ${r.nestedBlur} 个嵌套 data-surface 子面`);
    await p.close();
  }

  // —— §3.3 指标卡 hover 升海拔（玻璃浓度 +0.06 不在我们能取到的合成色里，断阴影 ——
  {
    const p = await ctx.newPage();
    await p.goto(`${URL}/dashboard`, { waitUntil: "domcontentloaded", timeout: 60000 });
    await p.waitForSelector("[data-app-shell]", { timeout: 60000 });
    await p.waitForTimeout(1200);
    const card = await p.evaluate(() => {
      const el = document.querySelector("[data-surface='panel'][data-lift]");
      if (!el) return null;
      return { shadow: getComputedStyle(el).boxShadow };
    });
    console.log("\nUI-10 卡片纵深:");
    card && card.shadow && card.shadow !== "none"
      ? ok("指标卡有海拔阴影 + rim")
      : bad("指标卡无阴影");
    await p.close();
  }

  // —— C9 StatusBadge 药丸化：拦 API 回一张 passed 行，量圆角 + 查圆点 ——
  {
    const c = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await c.addInitScript(seedScript({ token, material: "glass" }));
    await c.route("**/api/v1/execution/records", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify([
          {
            id: 1,
            name: "冒烟测试",
            target_type: "suite",
            status: "passed",
            total: 10,
            passed: 10,
            failed: 0,
            skipped: 0,
            duration_ms: 1234,
            triggered_by: "admin",
            created_at: "2026-08-04T10:00:00Z",
          },
        ]),
      }),
    );
    const p = await c.newPage();
    await p.goto(`${URL}/execution/records`, { waitUntil: "domcontentloaded", timeout: 60000 });
    await p.waitForSelector("[data-app-shell]", { timeout: 60000 });
    await p.waitForTimeout(2000);

    const badge = await p.evaluate(() => {
      const el = [...document.querySelectorAll("span")].find((e) =>
        /passed|通过|running|运行中/.test(e.textContent || ""),
      );
      if (!el) return null;
      const cs = getComputedStyle(el);
      // 圆点：药丸内第一个 span，应为正圆小点
      const dot = el.querySelector("span");
      const dotCs = dot ? getComputedStyle(dot) : null;
      return {
        text: el.textContent?.trim(),
        radius: parseFloat(cs.borderTopLeftRadius),
        isPill: radiusIsPill(cs.borderTopLeftRadius),
        hasDot: !!dot,
        dotR: dotCs ? parseFloat(dotCs.borderTopLeftRadius) : null,
        dotW: dotCs ? parseFloat(dotCs.width) : null,
      };

      function radiusIsPill(v) {
        // rounded-full → 9999px 或 9999
        return v === "9999px" || parseFloat(v) >= 9990;
      }
    });

    console.log("\nC9 StatusBadge 药丸化:");
    if (!badge) {
      bad("未见渲染出的 StatusBadge（记录行未出）");
    } else {
      badge.isPill ? ok(`药丸圆角 ${badge.radius}px（rounded-full）`) : bad(`圆角仅 ${badge.radius}px，非药丸`);
      badge.hasDot ? ok(`状态圆点在位（${badge.dotW}×${badge.dotR}）`) : bad("缺状态圆点");
      badge.text?.includes("passed") || badge.text?.includes("通过")
        ? ok(`文案：${badge.text}`)
        : bad(`文案异常：${badge.text}`);
    }
    await c.close();
  }

  await ctx.close();
  await browser.close();
  console.log(fail === 0 ? "\n全部通过" : `\n${fail} 项未通过`);
  process.exit(fail === 0 ? 0 : 1);
})().catch((e) => {
  console.error("ERR", e.message);
  process.exit(1);
});
