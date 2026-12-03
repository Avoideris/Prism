/**
 * 「UI 用例真跑起来了」门禁 + 取证（测试执行 → 执行记录）。
 *
 * 为什么要这一支：本轮故障的可见面全在执行记录里 —— 用户点执行，拿回一条
 * 「启动浏览器 失败」，错误一片空白（Windows 上 uvicorn --reload 把事件循环换成
 * SelectorEventLoop，Playwright 同步 API 起 node 驱动直接 NotImplementedError，
 * 而那个异常 str() 是空串）。后端单测能锁住策略修正，但「用户在执行记录里看到什么」
 * 只能在真页面上验。
 *
 * 断言的是最坏姿态：跑一条**注定失败**的录制用例（百度搜索框的可访问名是轮播热搜文案，
 * 隔天必然失效），要求：
 *   1. 第一步「打开页面」真的通过 —— 证明浏览器起来了，不是启动就死；
 *   2. 失败那步写清定位器与现场诊断 —— 不再是空错误、也不是光一句 Timeout。
 *
 * 先起 `npm run dev`（3066）与后端 3088，再 `node _verify_ui_exec_record.mjs [caseId]`。
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { realToken, seedScript } from "./_auth.mjs";

const CASE_ID = Number(process.argv[2] || 8);
const BASE = "http://localhost:3066";
const API = "http://localhost:3088/api/v1";
const SHOTS = "shots_recorder";

let failed = 0;
const ok = (m) => console.log("  ✓ " + m);
const bad = (m) => {
  console.log("  ✗ " + m);
  failed += 1;
};

const token = await realToken();

console.log(`[1] 先用接口真跑一遍用例 ${CASE_ID}（执行记录里才有东西可看）`);
const runResponse = await fetch(`${API}/execution/run`, {
  method: "POST",
  headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
  body: JSON.stringify({ case_ids: [CASE_ID], name: "UI 执行取证" }),
});
const runBody = await runResponse.json();
const results = runBody?.data?.results ?? [];
const steps = results[0]?.steps ?? [];
if (steps.length === 0) {
  bad(`用例没有产出任何步骤结果（用例级错误：${results[0]?.error ?? "无"}）`);
} else if (steps[0]?.name?.includes("启动浏览器")) {
  bad(`浏览器没起来：${steps[0]?.error || "（错误为空）"}`);
} else if (steps[0]?.status === "passed") {
  ok(`浏览器真起来了，第一步通过：${steps[0].name}`);
} else {
  bad(`第一步就失败了：${steps[0]?.name} — ${steps[0]?.error || "（错误为空）"}`);
}

const firstFailure = steps.find((s) => s.status !== "passed");
if (firstFailure) {
  if (firstFailure.error && firstFailure.error.trim()) ok("失败步骤带错误文本（不是空白）");
  else bad("失败步骤的错误是空的 —— 用户又只能看到「失败」两个字");
  if (/定位器|元素|不可见|命中/.test(firstFailure.error ?? "")) ok("错误里有现场诊断，不止一句 Timeout");
  else bad(`错误里没有任何诊断信息：${firstFailure.error}`);
}

console.log("[2] 打开执行记录页看同一条记录");
const browser = await chromium.launch();
const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
await ctx.addInitScript(seedScript({ token, theme: "light", material: "solid" }));
const page = await ctx.newPage();
const errors = [];
page.on("pageerror", (e) => errors.push(e.message.slice(0, 200)));
mkdirSync(SHOTS, { recursive: true });

await page.goto(`${BASE}/execution/records`, { waitUntil: "domcontentloaded", timeout: 90000 });
await page.waitForSelector("text=执行记录", { timeout: 90000 });
await page.waitForTimeout(1500);

// 最新一条记录的「查看」入口：表格第一行
const viewButton = page.getByRole("button", { name: /查看|详情|结果/ }).first();
if (await viewButton.count()) {
  await viewButton.click();
  await page.waitForTimeout(1800);
} else {
  bad("执行记录列表里找不到查看结果的入口");
}

const modal = page.locator("text=执行结果").first();
if (await modal.count()) ok("执行结果弹窗打开");
else bad("执行结果弹窗没打开");

const bodyText = await page.locator("body").innerText();
if (bodyText.includes("打开页面")) ok("弹窗里能看到「打开页面」这一步（浏览器真跑过）");
else bad("弹窗里看不到步骤明细");

if (!/启动浏览器/.test(bodyText)) ok("没有出现「启动浏览器」失败步骤");
else bad("仍然出现「启动浏览器」失败步骤");

if (/定位器: /.test(bodyText)) ok("失败原因在界面上带出了定位器");
else bad("界面上看不到定位器，用户仍不知道哪一步的哪个元素挂了");

await page.screenshot({ path: `${SHOTS}/ui-exec-record.png`, fullPage: true });

if (errors.length) bad(`页面报错：${errors.slice(0, 3).join(" | ")}`);
else ok("无页面级 JS 报错");

await browser.close();
console.log(failed === 0 ? `\n全部通过（截图在 ${SHOTS}/）` : `\n${failed} 项未通过`);
process.exit(failed === 0 ? 0 : 1);
