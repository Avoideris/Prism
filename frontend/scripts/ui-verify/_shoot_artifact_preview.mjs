// 一次性取证：Excel / XMind（新版+老版）产物预览的真实浏览器截图。
// 用法：前端 3066 在跑时 node scripts/ui-verify/_shoot_artifact_preview.mjs
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { realToken, seedScript } from "./_auth.mjs";

const FRONTEND = "http://127.0.0.1:3066";
const OUT = "shots_preview";
mkdirSync(OUT, { recursive: true });

const TARGETS = [
  { file: "预览演示-测试报告.xlsx", shot: "01-xlsx.png" },
  { file: "预览演示-测试方案.xmind", shot: "02-xmind-2021.png" },
  { file: "预览演示-压测计划-xmind8.xmind", shot: "03-xmind-8.png" },
];

const token = await realToken();
if (token === "fake-dev-token") throw new Error("后端没起，拿不到真实 token");
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1600, height: 900 } });
await page.addInitScript(seedScript({ token }));
await page.goto(`${FRONTEND}/ai/skills-artifacts`, { waitUntil: "networkidle" });
await page.waitForSelector("table tbody tr", { timeout: 30000 });

for (const t of TARGETS) {
  const row = page.locator("tbody tr", { hasText: t.file }).first();
  await row.waitFor({ timeout: 15000 });
  await row.locator('button[title="查看"]').click();
  // 等预览渲染出内容特征（表格或导图节点），而不是等一个固定时长
  await page.waitForSelector("text=正在", { state: "detached", timeout: 30000 }).catch(() => {});
  await page
    .waitForSelector(`[title="${t.file}"]`, { timeout: 30000 })
    .catch(() => {});
  await page.waitForTimeout(800);
  await page.screenshot({ path: `${OUT}/${t.shot}` });
  console.log("shot:", t.shot);
  await page.keyboard.press("Escape").catch(() => {});
  await page.locator("div.fixed.inset-0.z-50").click({ position: { x: 10, y: 10 } }).catch(() => {});
  await page.waitForTimeout(400);
}

await browser.close();
console.log("done");
