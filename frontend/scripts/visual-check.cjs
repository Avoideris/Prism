/* 视觉验证脚本：截图登录页 + 登录后核心页面，验证 AntD Pro 风格渲染。
   用法: node scripts/visual-check.cjs  (在 frontend 目录下, 依赖 playwright-core) */
const { chromium } = require("playwright-core");
const fs = require("fs");
const path = require("path");

const EXE = "C:\\Users\\LH\\AppData\\Local\\ms-playwright\\chromium-1234\\chrome-win64\\chrome.exe";
const BASE = "http://localhost:3066";
const OUT = path.join(__dirname, "..", ".visual-check");

const PAGES = [
  ["/dashboard", "dashboard"],
  ["/project/data", "project-data"],
  ["/execution/records", "execution-records"],
  ["/ai/chat", "ai-chat"],
  ["/system/users", "system-users"],
];

(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  const browser = await chromium.launch({ executablePath: EXE, headless: true });
  const page = await browser.newPage({ viewport: { width: 1600, height: 950 } });

  // 1) 登录页
  await page.goto(`${BASE}/login`, { waitUntil: "networkidle" });
  await page.screenshot({ path: path.join(OUT, "00-login.png") });

  // 2) 登录（走真实 UI）
  const inputs = page.locator("form input");
  await inputs.first().waitFor({ timeout: 15000 });
  await inputs.nth(0).fill("admin");
  await inputs.nth(1).fill("admin123");
  await page.locator('form button[type="submit"]').click();
  try {
    await page.waitForURL("**/dashboard**", { timeout: 10000 });
  } catch {
    await page.screenshot({ path: path.join(OUT, "01-login-failed.png") });
    console.log("LOGIN_FAILED — 已截 01-login-failed.png（可能后端未启动）");
    await browser.close();
    process.exit(1);
  }
  await page.waitForLoadState("networkidle");
  await page.waitForTimeout(800);
  await page.screenshot({ path: path.join(OUT, "01-dashboard.png") });

  // 3) 核心页面
  for (const [route, name] of PAGES.slice(1)) {
    try {
      await page.goto(`${BASE}${route}`, { waitUntil: "networkidle", timeout: 15000 });
      await page.waitForTimeout(600);
      await page.screenshot({ path: path.join(OUT, `${name}.png`) });
      console.log(`OK ${route}`);
    } catch (e) {
      console.log(`FAIL ${route}: ${e.message.split("\n")[0]}`);
    }
  }

  await browser.close();
  console.log("DONE →", OUT);
})();
