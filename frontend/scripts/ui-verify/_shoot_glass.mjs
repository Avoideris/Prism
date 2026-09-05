/**
 * P0 验收截图矩阵（需求文档 §6.2 UI-18）
 *   6 个代表页 × 明暗 2 档 × glass/solid 2 档 = 24 张
 *   + 1 张正交性验证（indigo 配色 + glass 材质，证明玻璃没被绑死在 frost 上）
 *
 * 仿 _shoot_full.mjs：先起 `npm run dev`（端口 3066），再 `node _shoot_glass.mjs`。
 * 材质/配色都靠 addInitScript 写 localStorage —— 与 layout.tsx 的防闪脚本同一入口，
 * 因此截到的就是首屏真实态，不是 hydration 之后被 JS 改出来的样子。
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { realToken, seedScript } from "./_auth.mjs";

const URL = "http://localhost:3066";
const OUT = "./shots_glass";

// 内页：要登录态
const PAGES = [
  ["dashboard", "/dashboard"],      // 指标区 + 图表：数据大屏感
  ["records", "/execution/records"], // 表格 data 面 + Segmented
  ["suites", "/design/suites"],      // 左右分栏 + 列表
  ["skills", "/ai/skills-market"],   // 卡片网格 + Switch + Modal
  ["menus", "/system/menus"],        // 树 + 表单
];

let TOKEN = null;

/** 内页种子：真 token + 主题三维（细节见 _auth.mjs）。 */
function seed({ theme, material, scheme }) {
  return seedScript({ token: TOKEN, theme, material, scheme });
}

/** 登录页种子：必须匿名。带 token 时 `/login` 会自己 replace 到 `/dashboard`，
 *  截出来的「登录页」其实是总览页 —— 这是独立 context 而不是同一个的原因。 */
function seedAnon({ theme, material, scheme }) {
  return seedScript({ anonymous: true, theme, material, scheme });
}

async function shoot(ctx, name, path) {
  const page = await ctx.newPage();
  await page.goto(`${URL}${path}`, { waitUntil: "domcontentloaded", timeout: 60000 });
  if (name.startsWith("login")) {
    /**
     * 门面页**不在 `(main)` 里**，压根没有 `[data-app-shell]` —— 等它会白等 60s 再抛，
     * 整支脚本停在这一张上（UI-18 那 25 张就一张都出不来）。等门面自己的锚点。
     * 顺带：原先这里等 2600ms 是给 three.js 的 dynamic chunk 和入场运镜留时间，
     * 立方体已删；现在等的是背景视频解码出第一帧，否则截到的是纯底色。
     */
    await page.waitForSelector("[data-landing-cta]", { timeout: 60000 });
    await page
      .waitForFunction(() => (document.querySelector("[data-landing-video]")?.readyState ?? 0) >= 2, {
        timeout: 15000,
      })
      .catch(() => {}); // 取不到 CDN 就拍纯底色版，别让整支脚本挂掉
    await page.waitForTimeout(400);
  } else {
    // dev server 首次访问某路由要现编译，域内容出来前 (main)/layout 一直是「加载中…」。
    // 等外壳挂出来再拍，否则前几张全是空白页。
    await page.waitForSelector("[data-app-shell]", { timeout: 60000 });
    // 玻璃是合成层 + SWR 首屏数据：再等一拍，避免截到骨架
    await page.waitForTimeout(2000);
  }
  await page.screenshot({ path: `${OUT}/${name}.png`, fullPage: true });
  console.log("shot:", name);
  await page.close();
}

(async () => {
  mkdirSync(OUT, { recursive: true });
  TOKEN = await realToken();
  const browser = await chromium.launch();

  for (const theme of ["light", "dark"]) {
    for (const material of ["glass", "solid"]) {
      const ctx = await browser.newContext({
        viewport: { width: 1440, height: 900 },
        deviceScaleFactor: 1,
      });
      await ctx.addInitScript(seed({ theme, material }));
      for (const [name, path] of PAGES) {
        await shoot(ctx, `${name}-${theme}-${material}`, path);
      }
      await ctx.close();

      // 登录页单独开匿名 context
      const anon = await browser.newContext({
        viewport: { width: 1440, height: 900 },
        deviceScaleFactor: 1,
      });
      await anon.addInitScript(seedAnon({ theme, material }));
      await shoot(anon, `login-${theme}-${material}`, "/login");
      await anon.close();
    }
  }

  // —— 正交性（UI-15）：换配色不掉玻璃 ——
  const ctx = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    deviceScaleFactor: 1,
  });
  await ctx.addInitScript(seed({ theme: "light", material: "glass", scheme: "indigo" }));
  await shoot(ctx, "orthogonal-indigo-glass", "/dashboard");
  await ctx.close();

  // —— 控件取证（UI-09）：C1/C2/C4 只在弹窗里出现，静态页截不到 ——
  for (const theme of ["light", "dark"]) {
    const c = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      deviceScaleFactor: 1,
    });
    await c.addInitScript(seed({ theme, material: "glass" }));

    // Sheet 式 Modal + Segmented 分段控件
    let p = await c.newPage();
    await p.goto(`${URL}/execution/records`, { waitUntil: "domcontentloaded", timeout: 60000 });
    await p.waitForSelector("[data-app-shell]", { timeout: 60000 });
    await p.getByRole("button", { name: "新建执行" }).first().click();
    await p.waitForSelector('[data-surface="overlay"]', { timeout: 15000 });
    await p.waitForTimeout(800);
    await p.screenshot({ path: `${OUT}/control-modal-segmented-${theme}.png` });
    console.log("shot: control-modal-segmented-" + theme);
    await p.close();

    // Switch 开关
    p = await c.newPage();
    await p.goto(`${URL}/system/menus`, { waitUntil: "domcontentloaded", timeout: 60000 });
    await p.waitForSelector("[data-app-shell]", { timeout: 60000 });
    await p.getByRole("button", { name: "新建菜单" }).first().click();
    await p.waitForSelector('[role="switch"]', { timeout: 15000 });
    await p.waitForTimeout(800);
    await p.screenshot({ path: `${OUT}/control-switch-${theme}.png` });
    console.log("shot: control-switch-" + theme);
    await p.close();

    await c.close();
  }

  await browser.close();
  console.log("DONE ->", OUT);
})().catch((e) => {
  console.error("ERR", e.message);
  process.exit(1);
});
