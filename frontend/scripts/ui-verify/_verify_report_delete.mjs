/**
 * 浏览器验收：报告管理页删除**自建**报告行（记录级清理已由后端单测 + 真机 curl 覆盖）。
 *
 * 只删带 "browser-gate throwaway" 标记的自造报告，绝不碰用户的报告行。登录态注入用
 * 外部传入的**已签发有效 token**（perf 轮次留下的登录锁定让 admin/admin123 会失败、
 * realToken 退回假 token 又会 401 踢回 /login——见 _auth.mjs 头注），故直接 seed 真 token。
 *
 * 断言：点垃圾桶 → 该行从表里消失、且顶部没有「删除报告失败」错误横幅。
 */
import { chromium } from "playwright-core";
import fs from "node:fs";
import { seedScript } from "./_auth.mjs";

const APP = process.env.APP || "http://127.0.0.1:3066";
const ROUTE = "/execution/reports";
const TOKEN = process.env.TOKEN || "";
const MARK = process.env.THROWAWAY_TEXT || "browser-gate throwaway";
const OUT = process.env.OUT || "C:/Users/LH/AppData/Local/Temp/shots_report_delete";

fs.mkdirSync(OUT, { recursive: true });

(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 });
  await ctx.addInitScript(seedScript({ token: TOKEN, theme: "light" }));
  const page = await ctx.newPage();

  // confirm("删除该报告？") 是原生对话框：必须在点击前挂好自动接受，否则 click 会挂住
  page.on("dialog", (d) => d.accept());

  await page.goto(`${APP}${ROUTE}`, { waitUntil: "domcontentloaded", timeout: 45000 });

  // 等表格与目标行出现（SWR 首拉 + 冷编译，给足时间）
  const row = page.locator("tr", { hasText: MARK });
  await row.first().waitFor({ state: "visible", timeout: 45000 });
  const before = await row.count();
  console.log("ROWS_BEFORE", before);
  await page.screenshot({ path: `${OUT}/before.png`, fullPage: true });

  // 点该行的垃圾桶（aria-label="删除"）
  await row.first().getByLabel("删除").click();

  // 该行应从 DOM 脱离（deleteReport 成功后 mutate("/reports") 重拉、行被移除）
  await row.first().waitFor({ state: "detached", timeout: 15000 });
  const after = await row.count();
  console.log("ROWS_AFTER", after);

  // 没有错误横幅（deleteReport 失败才会 setErr("删除报告失败")）
  const errCount = await page.getByText("删除报告失败").count();
  console.log("ERROR_BANNER", errCount);

  await page.screenshot({ path: `${OUT}/after.png`, fullPage: true });

  await browser.close();

  const ok = before >= 1 && after === 0 && errCount === 0;
  console.log(ok ? "GATE_PASS" : "GATE_FAIL");
  process.exit(ok ? 0 : 1);
})().catch((e) => {
  console.error("ERR", e && e.message ? e.message : e);
  process.exit(2);
});
