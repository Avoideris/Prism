/**
 * Allure 报告「与测试内容一致」浏览器验收（对应用户报障：
 * 「发现 allure 的报告跟我测试内容不一样，以 执行 1 个用例 为例」= execution_records #3）。
 *
 * 后端已证（tests/test_allure_report.py + scripts/e2e_allure_generate.py + 直连 build_allure_report）：
 * 以 record.logs 为规范源重建，官方 Allure 出真用例名/步骤/请求响应/提取，不含 test_atp_case
 * 机械节点 id、不含 ExecItem repr。这里钉的是**人在界面上走的那条路**，四件后端证不到的事：
 *
 *   ① 报告管理页「生成 Allure」→ 结果弹窗的文案是纠偏后的（「按执行日志重建」），
 *      绝不再显示旧的「用执行期真实结果」——那正是当初把空壳当源的说辞；
 *   ② 弹窗给的是「打开 Allure 报告」（官方，本机有 JRE），不是「非官方预览」；
 *   ③ 点开后经 :3066 的 /allure-reports 重写代理到后端静态挂载，报告真打开（不是 404）、
 *      是官方 Allure SPA；
 *   ④ 经同一条代理取回的报告数据（data/suites.json + data/test-cases/*.json）里，
 *      用例名是 record #3 的真名「测试」、步骤是「管理员登录」、含真实登录请求报文，
 *      且**不含** test_atp_case / ExecItem —— 即报告内容 = 这次执行的真实内容。
 *
 * 只读地打开用户已有的执行记录 #3；生成动作会新增一条报告行，收尾按每一样删掉
 * （见 gate-must-clean-every-artifact-it-creates）——只删本脚本自己 POST 出来的那些，
 * 不碰用户原有的报告行。
 *
 * 前置：前端 3066 + 后端 3088 在跑（后端须已载新代码）。
 * 用法：node scripts/ui-verify/_verify_allure_content.mjs
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { realToken, seedScript } from "./_auth.mjs";

const WEB = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";
const RECORD_ID = 3;
const OUT = new URL("./shots_allure/", import.meta.url).pathname.replace(/^\//, "");

const fail = [];
const ok = (label, cond, detail = "") => {
  console.log((cond ? "  [OK]   " : "  [FAIL] ") + label + (detail ? `  -> ${detail}` : ""));
  if (!cond) fail.push(label);
};

const call = async (method, path, token, body) => {
  const res = await fetch(API + path, {
    method,
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await res.text();
  let json = null;
  try {
    json = text ? JSON.parse(text) : null;
  } catch {
    json = text;
  }
  return { status: res.status, body: json };
};

(async () => {
  mkdirSync(OUT, { recursive: true });
  const token = await realToken();

  // 记录动作前 record #3 已有的报告行 id，收尾时只删「多出来的」——不碰用户原有的
  const reportsBefore = await call("GET", `/reports`, token);
  const idsBefore = new Set(
    (Array.isArray(reportsBefore.body?.data) ? reportsBefore.body.data : reportsBefore.body?.data?.items || [])
      .filter((r) => r.record_id === RECORD_ID)
      .map((r) => r.id)
  );
  console.log(`record #${RECORD_ID} 动作前已有报告行:`, [...idsBefore]);

  const browser = await chromium.launch();
  try {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await ctx.addInitScript(seedScript({ token, theme: "light", material: "solid" }));
    const page = await ctx.newPage();
    await page.goto(`${WEB}/execution/reports`, { waitUntil: "domcontentloaded", timeout: 90000 });

    // ---------- ①② 生成 Allure，结果弹窗文案纠偏 + 官方 ----------
    console.log("\n== ①② 生成 Allure（record #3）→ 结果弹窗 ==");
    await page.getByRole("button", { name: "生成报告" }).click();
    const genDlg = page.locator('[role="dialog"]').first();
    await genDlg.getByText("选择执行记录").waitFor({ timeout: 20000 });
    // 选中 record #3（option 的 value 就是记录 id，比按文案匹配稳）
    await genDlg.locator("select").selectOption(String(RECORD_ID));
    await genDlg.getByRole("button", { name: "生成 Allure" }).click();

    // 结果弹窗
    const resDlg = page.locator('[role="dialog"]').filter({ hasText: "Allure 报告" }).first();
    await resDlg.getByText(/按执行日志重建/).first().waitFor({ timeout: 60000 });
    const resText = (await resDlg.innerText()).replace(/\s+/g, " ");
    console.log("  弹窗文案：", resText.slice(0, 200));
    ok("结果弹窗文案是「按执行日志重建」（纠偏后）", resText.includes("按执行日志重建"));
    ok("不再显示旧文案「用执行期真实结果」", !resText.includes("用执行期真实结果"));
    ok("不再显示旧数据源标签「执行期真实结果（真时间轴）」", !resText.includes("执行期真实结果（真时间轴）"));
    ok("是官方报告（本机有 JRE）", resText.includes("官方报告"), resText.slice(0, 60));
    const openLink = resDlg.getByRole("link", { name: /打开 Allure 报告/ });
    ok("给的是「打开 Allure 报告」而非「非官方预览」", (await openLink.count()) > 0);
    await page.screenshot({ path: `${OUT}result_modal.png` });

    // ---------- ③ 点开 → 新标签 → 官方 Allure SPA ----------
    console.log("\n== ③ 打开报告（经 :3066 /allure-reports 代理）==");
    const [report] = await Promise.all([ctx.waitForEvent("page"), openLink.first().click()]);
    await report.waitForLoadState("domcontentloaded");
    const reportUrl = report.url();
    ok("报告在新标签打开，URL 走 /allure-reports/record-3", /\/allure-reports\/record-3\/html\//.test(reportUrl), reportUrl);
    const shell = await report.content();
    ok("是官方 Allure SPA（index.html 引 assets 脚本，不是我们的降级页）",
      /assets\//.test(shell) && !shell.includes("非官方"));

    // ---------- ④ 经同一条代理取回报告数据：内容 = 这次执行的真实内容 ----------
    console.log("\n== ④ 报告数据内容核对（经代理读回）==");
    const base = reportUrl.slice(0, reportUrl.indexOf("/html/") + 6); // .../record-3/html/
    const suitesRes = await report.request.get(base + "data/suites.json");
    ok("data/suites.json 经代理可取（不是 404）", suitesRes.ok(), `HTTP ${suitesRes.status()}`);
    const suitesText = await suitesRes.text();
    ok("套件树里是真用例名「测试」", suitesText.includes("测试"));
    ok("套件树里没有机械节点 test_atp_case", !suitesText.includes("test_atp_case"));

    // 从 suites.json 掏出用例 uid，取回该用例明细，验步骤名 + 请求报文（附件）
    let uid = null;
    try {
      const walk = (n) => {
        if (n?.uid && !n.children) return [n.uid];
        return (n?.children || []).flatMap(walk);
      };
      const parsed = JSON.parse(suitesText);
      uid = walk(parsed)[0] || null;
    } catch {
      /* 结构解析失败则跳过 uid 明细，suites 那两条已足够定性 */
    }
    ok("从套件树定位到用例明细 uid", !!uid, String(uid));
    if (uid) {
      const tcRes = await report.request.get(base + `data/test-cases/${uid}.json`);
      ok("用例明细经代理可取", tcRes.ok(), `HTTP ${tcRes.status()}`);
      const tcText = await tcRes.text();
      ok("用例明细含真步骤名「管理员登录」", tcText.includes("管理员登录"));
      ok("用例明细不含 ExecItem repr 泄漏", !tcText.includes("ExecItem"));
      // 步骤的请求/响应/提取是 allure 附件（单独文件），据 source 经同一条代理取回来验内容
      const sources = [];
      try {
        const walkAtt = (n) => {
          (n?.attachments || []).forEach((a) => a?.source && sources.push(a.source));
          (n?.steps || []).forEach(walkAtt);
          if (n?.testStage) walkAtt(n.testStage);
        };
        walkAtt(JSON.parse(tcText));
      } catch {
        /* 结构异常则下面按 0 附件处理 */
      }
      ok("用例明细挂了步骤附件（请求/响应/提取）", sources.length > 0, `${sources.length} 个`);
      let attBlob = "";
      for (const s of sources) {
        const r = await report.request.get(base + `data/attachments/${s}`);
        if (r.ok()) attBlob += await r.text();
      }
      ok("附件经代理取回真实登录请求 118.31.53.69", attBlob.includes("118.31.53.69"));
      ok("附件里有提取的 access_token", attBlob.includes("access_token"));
    }

    // 让 SPA 渲染完再截图（肉眼可核）
    await report.waitForLoadState("networkidle").catch(() => {});
    await report.waitForTimeout(1500);
    await report.screenshot({ path: `${OUT}allure_report_overview.png`, fullPage: true });
    // 切到「套件」视图，能看到「测试」这条
    await report.goto(reportUrl.split("#")[0] + "#suites", { waitUntil: "domcontentloaded" }).catch(() => {});
    await report.waitForTimeout(1500);
    await report.screenshot({ path: `${OUT}allure_report_suites.png`, fullPage: true });
    console.log(`  截图目录：${OUT}`);
    await report.close();
  } finally {
    // ---------- 收尾：只删本脚本 POST 出来的报告行（走平台端点，不动用户原有的）----------
    console.log("\n== 收尾清理 ==");
    const after = await call("GET", `/reports`, token);
    const rows = Array.isArray(after.body?.data) ? after.body.data : after.body?.data?.items || [];
    const mine = rows.filter((r) => r.record_id === RECORD_ID && !idsBefore.has(r.id));
    for (const r of mine) {
      const d = await call("DELETE", `/reports/${r.id}`, token);
      ok(`删掉本脚本生成的报告行 #${r.id}`, d.status === 200, `HTTP ${d.status}`);
    }
    if (!mine.length) console.log("  （没有多出来的报告行，无需清理）");
    await browser.close();
  }

  console.log("\n" + "=".repeat(60));
  console.log(fail.length ? `${fail.length} 项失败：\n  - ${fail.join("\n  - ")}` : "全部通过");
  process.exit(fail.length ? 1 : 0);
})();
