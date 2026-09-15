// 一次性取证：AI 对话 RAG 引用来源展开态截图。
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { realToken, seedScript } from "./_auth.mjs";

const FRONTEND = "http://127.0.0.1:3066";
mkdirSync("shots_kb", { recursive: true });
const token = await realToken();
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1600, height: 900 } });
await page.addInitScript(seedScript({ token }));
await page.goto(`${FRONTEND}/ai/chat`, { waitUntil: "networkidle" });
await page.waitForTimeout(1000);
// 打开最近一个会话（列表第一项）
const item = page.locator("[class*=cursor-pointer]").filter({ hasText: "WeKnora" }).first();
await item.click({ timeout: 15000 }).catch(() => {});
await page.waitForTimeout(1500);
// 展开引用来源
const btn = page.getByRole("button", { name: /引用来源/ }).last();
await btn.click({ timeout: 15000 });
await page.waitForTimeout(500);
await page.screenshot({ path: "shots_kb/03-chat-citations.png" });
console.log("shot: 03-chat-citations.png");
await browser.close();
