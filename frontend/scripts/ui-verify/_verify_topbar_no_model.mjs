/**
 * 全局顶栏移除「模型快速切换」后的取证。
 *
 * 为什么删个按钮也要跑浏览器：这块的 `ml-auto` 是右侧图标簇唯一的靠右依据。
 * 搜索框在 md 以下是 `hidden`，被删掉的模型块正是那个带 `ml-auto` 的元素，
 * 忘了把它挪给配色按钮的话，**宽屏一切正常、只有窄屏**的配色/明暗/通知/头像
 * 会整簇塌到汉堡菜单旁边——按最坏姿态取证就是为了逮住这种只在一个断点犯的错。
 *
 * 断言三层：① 切换按钮真的没了（含它的下拉）；② 两个断点下最后一个控件都贴右
 * 边距；③ 顶栏其余四个入口一个不少（别把邻居一起删了）。
 *
 * 前置：前端 3066 在跑（后端可选，纯布局断言不需要真数据）。
 * 用法：node _verify_topbar_no_model.mjs
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { realToken, seedScript } from "./_auth.mjs";

const WEB = "http://localhost:3066";
const OUT = new URL("./shots_topbar/", import.meta.url).pathname.replace(/^\//, "");

// px-4（16px）在 <sm，px-6（24px）在 sm 及以上——断言贴边要按各自的内边距比
const CASES = [
  { name: "wide", width: 1440, height: 900, pad: 24 },
  { name: "narrow", width: 390, height: 844, pad: 16 },
];

(async () => {
  mkdirSync(OUT, { recursive: true });
  const token = await realToken();
  const fail = [];

  const browser = await chromium.launch();
  for (const c of CASES) {
    const ctx = await browser.newContext({ viewport: { width: c.width, height: c.height } });
    await ctx.addInitScript(seedScript({ token, theme: "light", material: "solid" }));
    const page = await ctx.newPage();
    await page.goto(`${WEB}/dashboard`, { waitUntil: "networkidle" });
    await page.waitForSelector("header", { timeout: 15000 });

    // ① 入口彻底消失：按钮、它的 aria-label、下拉里的标题文案
    const leftovers = await page.evaluate(() => ({
      byLabel: document.querySelectorAll('[aria-label="切换默认大模型"]').length,
      byTitle: Array.from(document.querySelectorAll("header *")).filter((n) =>
        (n.textContent || "").trim() === "默认大模型" || (n.textContent || "").trim() === "未设默认",
      ).length,
    }));
    if (leftovers.byLabel !== 0) fail.push(`${c.name}: 切换按钮仍在（${leftovers.byLabel} 个）`);
    if (leftovers.byTitle !== 0) fail.push(`${c.name}: 顶栏仍有模型文案残留（${leftovers.byTitle} 处）`);

    // ② 右侧图标簇必须贴右：最后一个可交互控件的右边缘 ≈ header 右边缘 - padding
    const geo = await page.evaluate(() => {
      const header = document.querySelector("header");
      const hb = header.getBoundingClientRect();
      const controls = Array.from(header.querySelectorAll("button")).map((b) => {
        const r = b.getBoundingClientRect();
        return { label: b.getAttribute("aria-label") || (b.textContent || "").trim().slice(0, 12), right: r.right, left: r.left };
      });
      return { headerRight: hb.right, controls };
    });
    const last = geo.controls.at(-1);
    const gap = geo.headerRight - last.right;
    // 2px 容差：亚像素布局下 getBoundingClientRect 常带小数
    if (Math.abs(gap - c.pad) > 2) {
      fail.push(`${c.name}: 右侧控件未贴边——「${last.label}」距 header 右缘 ${gap.toFixed(1)}px，应为 ${c.pad}px`);
    }

    // ③ 邻居齐全
    for (const label of ["选择配色方案", "切换明暗", "通知"]) {
      if (!(await page.locator(`header [aria-label="${label}"]`).count())) {
        fail.push(`${c.name}: 顶栏少了「${label}」`);
      }
    }

    await page.locator("header").screenshot({ path: `${OUT}topbar_${c.name}.png` });
    console.log(
      `${c.name} ${c.width}px：控件 ${geo.controls.length} 个 [${geo.controls.map((x) => x.label).join(" | ")}]，末件右缘距边 ${gap.toFixed(1)}px`,
    );
    await ctx.close();
  }
  await browser.close();

  if (fail.length) {
    console.log("\n未通过：");
    fail.forEach((f) => console.log("  - " + f));
    process.exit(1);
  }
  console.log(`\n通过：模型切换入口已移除，两个断点下右侧图标簇均贴边。截图见 ${OUT}`);
})();
