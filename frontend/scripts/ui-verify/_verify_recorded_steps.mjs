/**
 * 「录制结果落进 UI 步骤」门禁 + 取证。
 *
 * 为什么要单独一支：录制这条链有三段（codegen 子进程 → 脚本解析 → 步骤落库/回显），
 * 后端单测只盖到中间两段，「用户在编辑器里到底看不看得见」只能在真页面上验。
 * 本轮用户报的正是「录了东西但步骤页签空的」——症状全在最后一段。
 *
 * 断言的是最坏姿态：拿一条**解析器上线前**录的老用例（ui_steps 为空、script_source 有内容），
 * 点「按录制脚本生成步骤」，要求步骤卡片真出现、元素下拉能回显（不能是空的 select，
 * 那是元素缓存没重拉的经典症状）。
 *
 * 先起 `npm run dev`（3066）与后端 3088，再 `node _verify_recorded_steps.mjs [caseId]`。
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { realToken, seedScript } from "./_auth.mjs";

const CASE_ID = Number(process.argv[2] || 8);
const BASE = "http://localhost:3066";
const SHOTS = "shots_recorder";

let failed = 0;
const ok = (m) => console.log("  ✓ " + m);
const bad = (m) => {
  console.log("  ✗ " + m);
  failed += 1;
};

const browser = await chromium.launch();
const token = await realToken();
const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
await ctx.addInitScript(seedScript({ token, theme: "light", material: "solid" }));
const page = await ctx.newPage();
const errors = [];
page.on("pageerror", (e) => errors.push(e.message.slice(0, 200)));

mkdirSync(SHOTS, { recursive: true });

console.log(`[1] 打开用例 ${CASE_ID} 的 UI 步骤页签`);
await page.goto(`${BASE}/design/cases/${CASE_ID}`, { waitUntil: "domcontentloaded", timeout: 90000 });
await page.waitForSelector("text=UI 步骤", { timeout: 90000 });
await page.waitForTimeout(1200);

const reparseButton = page.getByRole("button", { name: "按录制脚本生成步骤" }).first();
if (await reparseButton.count()) ok("「按录制脚本生成步骤」入口存在");
else bad("找不到「按录制脚本生成步骤」按钮（有录制脚本的用例必须给出这个入口）");

// 步骤数：详情页头部那句「N 个 UI 步骤」是唯一的权威计数
const countText = async () => (await page.locator("text=/\\d+ 个 UI 步骤/").first().textContent()) ?? "";
console.log("    " + (await countText()).trim());

console.log("[2] 点按钮重新生成步骤");
page.once("dialog", (d) => d.accept()); // 覆盖既有步骤时会 confirm
await reparseButton.click();
await page.waitForTimeout(2500);
await page.screenshot({ path: `${SHOTS}/recorded-steps-after-reparse.png`, fullPage: true });

const after = (await countText()).trim();
const stepCount = Number(after.match(/(\d+)/)?.[1] ?? 0);
if (stepCount > 0) ok(`步骤已生成：${after}`);
else bad(`步骤仍为空：${after}`);

const cards = await page.locator("text=/^点击「/").count();
if (cards > 0) ok(`步骤标题带操作对象（${cards} 张点击卡片）`);
else bad("步骤卡片上看不到「点击「…」」这类操作对象，用户仍然不知道自己点了什么");

console.log("[3] 元素下拉必须能回显（空 select = 元素缓存没重拉）");
// 展开第一个带元素的步骤，读元素下拉的当前选中项
const elementSelects = page.locator("select").filter({ hasText: "选择元素" });
const selectCount = await elementSelects.count();
if (selectCount === 0) {
  bad("没有找到元素下拉，无法确认回显");
} else {
  const labels = [];
  for (let i = 0; i < selectCount; i += 1) {
    labels.push(
      await elementSelects.nth(i).evaluate((el) => {
        const option = el.selectedOptions?.[0];
        return option ? option.textContent.trim() : "";
      })
    );
  }
  const filled = labels.filter((l) => l && l !== "选择元素");
  if (filled.length > 0) ok(`元素下拉回显正常：${filled.slice(0, 3).join(" / ")}`);
  else bad(`元素下拉全是空的（labels=${JSON.stringify(labels)}）—— 新建的元素没被重新拉取`);
}

console.log("[4] 「录制脚本」页签仍留原始脚本");
const scriptTab = page.getByRole("button", { name: "录制脚本" }).first();
if (await scriptTab.count()) {
  await scriptTab.click();
  await page.waitForTimeout(1500);
  await page.screenshot({ path: `${SHOTS}/recorded-script-tab.png`, fullPage: true });
  const hasCodegen = await page.locator("text=/playwright|page\\./").first().count();
  if (hasCodegen) ok("原始 pytest 脚本仍在「录制脚本」页签");
  else bad("「录制脚本」页签里看不到脚本内容");
} else {
  bad("没有「录制脚本」页签（script_source 应当仍在库里）");
}

if (errors.length) bad(`页面报错：${errors.slice(0, 3).join(" | ")}`);
else ok("无页面级 JS 报错");

await browser.close();
console.log(failed === 0 ? `\n全部通过（截图在 ${SHOTS}/）` : `\n${failed} 项未通过`);
process.exit(failed === 0 ? 0 : 1);
