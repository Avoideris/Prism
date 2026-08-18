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

const URL = "http://localhost:3066";
const OUT = "./shots_glass";

const PAGES = [
  ["dashboard", "/dashboard"],      // 指标区 + 图表：数据大屏感
  ["records", "/execution/records"], // 表格 data 面 + Segmented
  ["suites", "/design/suites"],      // 左右分栏 + 列表
  ["skills", "/ai/skills-market"],   // 卡片网格 + Switch + Modal
  ["menus", "/system/menus"],        // 树 + 表单
  ["login", "/login"],               // 无 shell 的独立页
];

/** 把主题三维写进 localStorage：明暗 / 材质 / 配色。
 *  material-touched=1 是必需的：不置位时用户没手动改过材质，切配色会按色板的
 *  defaultMaterial 覆盖，solid 档会被 frost 拉回 glass，24 张就退化成 12 张。 */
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

async function shoot(ctx, name, path) {
  const page = await ctx.newPage();
  await page.goto(`${URL}${path}`, { waitUntil: "domcontentloaded", timeout: 60000 });
  // dev server 首次访问某路由要现编译，域内容出来前 (main)/layout 一直是「加载中…」。
  // 等外壳挂出来再拍，否则 24 张里前几张全是空白页。login 页没有外壳，跳过等待。
  if (name.startsWith("login")) {
    await page.waitForTimeout(1200);
  } else {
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
