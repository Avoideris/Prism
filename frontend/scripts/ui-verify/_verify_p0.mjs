/**
 * P0 验收的 DOM 断言（UI-01 / UI-04 / UI-07）——截图看不出来的那几条。
 * 需先起 `npm run dev`（3066），然后 `node _verify_p0.mjs`。
 *
 * 口径按 §6 v2（2026-08-18 第十五轮业务决断：收编 Art Design Pro 风）：
 * 默认档是 `art-design + solid`，玻璃是可切换材质档；圆角刻度为面 8px / 浮层 16px /
 * 控件 10px。原先本脚本按 `frost + glass` + 面 ≥16px 验收，与 `themes.test.ts` 的
 * 默认值断言互相打架，本次一并对齐到基线现行表格。
 * UI-07/UI-16（磨砂排除清单、每屏磨砂预算）只有在 glass 档才有意义，下面那段循环
 * 仍显式切到 glass 再测——圆角与材质无关，同一套 token 两档共用。
 */
import { chromium } from "playwright-core";

const URL = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";
const PAGES = ["/dashboard", "/execution/records", "/design/suites", "/system/menus"];

/** 允许带 backdrop-filter 的白名单：只有这四类 data-surface。 */
const ALLOWED = new Set(["shell", "panel", "data", "overlay"]);

/** 真登录拿 token：后端在跑时假 token 会 401 → 前端跳登录页，evaluate 会撞上导航。 */
async function realToken() {
  try {
    const res = await fetch(`${API}/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: "admin", password: "admin123" }),
    });
    if (res.ok) return (await res.json()).access_token;
  } catch {
    /* 后端没起：退回假 token，纯样式断言照样能验 */
  }
  return "fake-dev-token";
}

let auth = "";

(async () => {
  const token = await realToken();
  auth = `(function(){try{
  localStorage.setItem('atp_token',${JSON.stringify(token)});
  localStorage.setItem('atp_user',JSON.stringify({id:1,username:'admin',nickname:'Admin',roles:[],permissions:['*']}));
}catch(e){}})();`;
  const browser = await chromium.launch();
  let fail = 0;
  const bad = (msg) => { console.log("  ✗", msg); fail++; };
  const ok = (msg) => console.log("  ✓", msg);

  // —— UI-01：清空 localStorage 后首访即 art-design + solid（§6 v2） ——
  {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await ctx.addInitScript(auth); // 只放 token，不放任何主题键
    const p = await ctx.newPage();
    await p.goto(`${URL}/dashboard`, { waitUntil: "domcontentloaded", timeout: 60000 });
    await p.waitForSelector("[data-app-shell]", { timeout: 60000 });
    const attrs = await p.evaluate(() => ({
      scheme: document.documentElement.getAttribute("data-color-scheme"),
      material: document.documentElement.getAttribute("data-material"),
    }));
    console.log("UI-01 默认主题:");
    attrs.scheme === "art-design" ? ok("data-color-scheme=art-design") : bad(`scheme=${attrs.scheme}`);
    attrs.material === "solid" ? ok("data-material=solid") : bad(`material=${attrs.material}`);
    await ctx.close();
  }

  // —— UI-03：老用户配色不被推翻 ——
  {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await ctx.addInitScript(auth + `localStorage.setItem('color-scheme','corporate');`);
    const p = await ctx.newPage();
    await p.goto(`${URL}/dashboard`, { waitUntil: "domcontentloaded", timeout: 60000 });
    await p.waitForSelector("[data-app-shell]", { timeout: 60000 });
    const s = await p.evaluate(() => document.documentElement.getAttribute("data-color-scheme"));
    console.log("UI-03 老用户配色:");
    s === "corporate" ? ok("仍为 corporate") : bad(`被改成 ${s}`);
    await ctx.close();
  }

  // —— UI-08：侧栏选中态 = 淡染底 + 左侧 3px 竖条（§6 v2；旧基线要求药丸胶囊，已作废） ——
  {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await ctx.addInitScript(auth);
    const p = await ctx.newPage();
    await p.goto(`${URL}/dashboard`, { waitUntil: "domcontentloaded", timeout: 60000 });
    await p.waitForSelector("[data-app-shell]", { timeout: 60000 });
    const active = p.locator("aside[data-shell-deep] a.nav-item-active").first();
    console.log("UI-08 侧栏选中态:");
    if (await active.count()) {
      const m = await active.evaluate((el) => {
        const cs = getComputedStyle(el);
        const bar = getComputedStyle(el, "::before");
        return {
          bg: cs.backgroundColor,
          radius: parseFloat(cs.borderTopLeftRadius),
          transform: cs.transform,
          barWidth: parseFloat(bar.width),
          barLeft: bar.left,
          barRadius: bar.borderTopRightRadius,
        };
      });
      // 淡染底：有色但半透（alpha < 1）——整条实心方块会是 alpha=1
      const alpha = /rgba?\([^)]*?,\s*([\d.]+)\)/.exec(m.bg);
      const semi = m.bg !== "rgba(0, 0, 0, 0)" && alpha && parseFloat(alpha[1]) < 1;
      semi ? ok(`淡染底 ${m.bg}`) : bad(`选中底不是淡染：${m.bg}`);
      m.radius >= 6 && m.radius <= 12
        ? ok(`选中项圆角 ${m.radius}px（v2 刻度，非药丸）`)
        : bad(`选中项圆角 ${m.radius}px 超出 v2 刻度 6～12px`);
      m.barWidth === 3 ? ok("左侧竖条 3px 在位") : bad(`左侧竖条宽度 ${m.barWidth}px`);
      m.transform === "none" ? ok("无 transform 位移") : bad(`选中项带位移 ${m.transform}`);
    } else {
      bad("找不到 a.nav-item-active——选中态类名或 Sidebar 结构变了");
    }
    await ctx.close();
  }

  // —— UI-04 / UI-07：逐页查圆角刻度与磨砂分布 ——
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await ctx.addInitScript(auth + `localStorage.setItem('material','glass');localStorage.setItem('material-touched','1');`);

  for (const path of PAGES) {
    const p = await ctx.newPage();
    await p.goto(`${URL}${path}`, { waitUntil: "domcontentloaded", timeout: 60000 });
    await p.waitForSelector("[data-app-shell]", { timeout: 60000 });
    await p.waitForTimeout(1500);

    const r = await p.evaluate((allowed) => {
      const blurred = [...document.querySelectorAll("*")].filter((el) => {
        const cs = getComputedStyle(el);
        const f = cs.backdropFilter || cs.webkitBackdropFilter;
        return f && f !== "none";
      });
      const offenders = blurred
        .filter((el) => !allowed.includes(el.getAttribute("data-surface")))
        .map((el) => `${el.tagName.toLowerCase()}.${(el.className || "").toString().slice(0, 50)}`);

      // 面（panel/data/overlay）按 §6 v2 刻度：卡片/表格 8px，浮层 16px（浮层单独取样，见下）
      // 控件（button/input/select）应 ≤12px
      const surfaces = [...document.querySelectorAll('[data-surface="panel"],[data-surface="data"]')]
        .map((el) => parseFloat(getComputedStyle(el).borderTopLeftRadius));
      const controls = [...document.querySelectorAll("input:not([type=checkbox]):not([type=radio]), select")]
        .map((el) => parseFloat(getComputedStyle(el).borderTopLeftRadius))
        // 搜索框是有意的胶囊（rounded-full），不参与控件圆角上限判定
        .filter((v) => v < 100);

      return {
        blurCount: blurred.length,
        offenders,
        minSurface: surfaces.length ? Math.min(...surfaces) : null,
        maxSurface: surfaces.length ? Math.max(...surfaces) : null,
        maxControl: controls.length ? Math.max(...controls) : null,
      };
    }, [...ALLOWED]);

    console.log(`\n${path}`);
    console.log(`  磨砂元素 ${r.blurCount} 个（预算 ≤12）`);
    r.blurCount <= 12 ? ok("UI-16 数量在预算内") : bad(`UI-16 超预算：${r.blurCount}`);
    r.offenders.length === 0
      ? ok("UI-07 无排除清单外的磨砂")
      : bad(`UI-07 越界磨砂：${r.offenders.join(" | ")}`);
    if (r.minSurface !== null)
      r.minSurface >= 8 && r.maxSurface <= 12
        ? ok(`UI-04 面圆角 ${r.minSurface}~${r.maxSurface}px（v2 刻度 8px 档）`)
        : bad(`UI-04 面圆角 ${r.minSurface}~${r.maxSurface}px，超出 v2 刻度 8～12px`);
    if (r.maxControl !== null)
      r.maxControl <= 12 ? ok(`UI-04 控件圆角最大 ${r.maxControl}px`) : bad(`UI-04 控件被撑成 ${r.maxControl}px`);

    await p.close();
  }

  await ctx.close();

  // —— UI-04 的「浮层 16px 档」：弹窗（overlay）单独取样，
  //    顺带验 UI-05 的浮层阴影重于卡片。 ——
  {
    const c = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await c.addInitScript(auth + `localStorage.setItem('material','glass');localStorage.setItem('material-touched','1');`);
    const p = await c.newPage();
    await p.goto(`${URL}/execution/records`, { waitUntil: "domcontentloaded", timeout: 60000 });
    await p.waitForSelector("[data-app-shell]", { timeout: 60000 });
    await p.getByRole("button", { name: "新建执行" }).first().click();
    await p.waitForSelector('[data-surface="overlay"]', { timeout: 15000 });
    const m = await p.evaluate(() => {
      const el = document.querySelector('[data-surface="overlay"]');
      const shell = document.querySelector('[data-surface="shell"]');
      const cs = getComputedStyle(el);
      return {
        radius: parseFloat(cs.borderTopLeftRadius),
        shadow: cs.boxShadow,
        shellShadow: shell ? getComputedStyle(shell).boxShadow : null,
        maskBlur: (() => {
          const mask = el.previousElementSibling;
          const f = mask ? getComputedStyle(mask).backdropFilter : "none";
          return f;
        })(),
      };
    });
    console.log("\n弹窗（overlay）");
    m.radius >= 16 ? ok(`UI-04 浮层圆角 ${m.radius}px（v2 刻度 16px 档）`) : bad(`UI-04 浮层圆角只有 ${m.radius}px`);
    m.shadow && m.shadow !== "none" ? ok("UI-05 浮层有阴影阶梯") : bad("UI-05 浮层无阴影");
    m.shadow.includes("inset") ? ok("UI-05 顶部 1px 亮边在位") : bad("UI-05 缺顶光");
    m.shellShadow && m.shellShadow !== "none" ? ok("UI-05 外壳有 e1 贴地阴影") : bad("UI-05 外壳无阴影");
    m.maskBlur === "none" ? ok("UI-04 遮罩不带 blur（无双层模糊）") : bad(`遮罩带 blur: ${m.maskBlur}`);
    await c.close();
  }

  await browser.close();
  console.log(fail === 0 ? "\n全部通过" : `\n${fail} 项未通过`);
  process.exit(fail === 0 ? 0 : 1);
})().catch((e) => {
  console.error("ERR", e.message);
  process.exit(1);
});
