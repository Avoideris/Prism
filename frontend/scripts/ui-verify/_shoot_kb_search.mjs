// 一次性取证：知识库检索测试面板（混合/语义/全文三模式 + 双路分数）真实截图。
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { realToken, seedScript } from "./_auth.mjs";

const FRONTEND = "http://127.0.0.1:3066";
mkdirSync("shots_kb", { recursive: true });
const token = await realToken();
if (token === "fake-dev-token") throw new Error("后端没起");

const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1600, height: 900 } });
await page.addInitScript(seedScript({ token }));
await page.goto(`${FRONTEND}/ai/knowledge`, { waitUntil: "networkidle" });
await page.waitForSelector("text=检索测试", { timeout: 30000 });

// 选中"售后政策库"
await page.locator("text=售后政策库").first().click();
await page.waitForTimeout(600);
// 输入查询并检索（混合模式默认）
await page.locator('input[placeholder*="查询语句"]').fill("退货后钱多久到账");
await page.getByRole("button", { name: "检索", exact: true }).click();
await page.waitForTimeout(1200);
await page.screenshot({ path: "shots_kb/01-hybrid.png" });
console.log("shot: 01-hybrid.png");

// 切到全文模式再检一次
await page.getByRole("tab", { name: "全文检索" }).click();
await page.getByRole("button", { name: "检索", exact: true }).click();
await page.waitForTimeout(1200);
await page.screenshot({ path: "shots_kb/02-fulltext.png" });
console.log("shot: 02-fulltext.png");

await browser.close();
console.log("done");
