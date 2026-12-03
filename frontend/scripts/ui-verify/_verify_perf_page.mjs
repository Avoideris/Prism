/**
 * 性能测试页取证（2026-08-24，对应「性能测试还没测过，看下能不能用」）。
 *
 * 后端那侧的门禁是 `backend/scripts/e2e_perf_run.py`（引擎、指标、报文、历史）。
 * 这里钉的是**人在界面上真能走完这条路**，四件后端门禁证不到的事：
 *
 *   ① 线程组的三个入参在界面上都是活的：并发滑块能拖、持续时间滑块能拖
 *      （改前 min=max=30，那根滑块焊死了，只能压 30s）、每秒启动会按并发数夹住；
 *   ② 加压比持续时间还长时当场有告警——这次压不到满并发，事后从指标里发现太晚；
 *   ③ 界面填的参数真的落到后端并读回来（列表行上要看得见每秒启动，
 *      否则存了什么只能靠猜，页面上没有编辑线程组的入口）；
 *   ④ 点「开始压测」后指标区真出数，并且带上「引擎 / 加压」那一行——
 *      「并发量」报的是真起来的并发，没到满并发必须在这里说清楚。
 *
 * 被压目标是脚本自己起的回声服务，一个字节都不出网。
 * 造了计划 + 线程组 + 接口资产，收尾按每一样删干净（删计划连带线程组和压测结果）。
 *
 * 前置：前端 3066 + 后端 3088 在跑，库里至少一个项目。
 * 用法：node scripts/ui-verify/_verify_perf_page.mjs
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { createServer } from "node:http";
import { realToken, seedScript } from "./_auth.mjs";

const WEB = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";
const ECHO_PORT = 8975;
const OUT = new URL("./shots_perf/", import.meta.url).pathname.replace(/^\//, "");

const USERS = 6;
const SPAWN = 3;
const DURATION = 5;

const fail = [];
const ok = (label, cond, detail = "") => {
  console.log((cond ? "  [OK]   " : "  [FAIL] ") + label + (detail ? `  -> ${detail}` : ""));
  if (!cond) fail.push(label);
};
const unwrap = (b) =>
  Array.isArray(b) ? b : b?.items || b?.data?.items || (Array.isArray(b?.data) ? b.data : []);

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

  let echoHits = 0;
  const echo = createServer((req, res) => {
    echoHits += 1;
    req.resume();
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end('{"ok":true}');
  });
  await new Promise((r) => echo.listen(ECHO_PORT, "127.0.0.1", r));
  console.log(`回声服务已起：127.0.0.1:${ECHO_PORT}`);

  const token = await realToken();
  const auth = { Authorization: `Bearer ${token}` };
  const projects = unwrap(await (await fetch(`${API}/projects`, { headers: auth })).json());
  if (!projects.length) {
    console.log("库里一个项目都没有，先建一个项目再跑本门禁。");
    process.exit(1);
  }
  // 页面的项目下拉默认取 projects[0]，造数必须落在同一个项目里
  const pid = projects[0].id;
  console.log(`项目 #${pid} ${projects[0].name}`);

  let apiId = null;
  let planId = null;
  const browser = await chromium.launch();
  try {
    const created = await call("POST", "/design/apis", token, {
      project_id: pid,
      name: "取证 压测目标（本机回声）",
      method: "GET",
      path: `http://127.0.0.1:${ECHO_PORT}/perf/ui`,
    });
    apiId = created.body?.id ?? created.body?.data?.id ?? null;
    ok("接口资产建好（绝对 URL，压测不依赖环境）", !!apiId, `HTTP ${created.status}`);

    const planRes = await call("POST", "/perf/plans", token, {
      project_id: pid,
      name: "取证 性能计划（UI）",
    });
    planId = planRes.body?.data?.id ?? null;
    ok("性能计划建好", !!planId, `HTTP ${planRes.status}`);
    if (!apiId || !planId) return;

    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await ctx.addInitScript(seedScript({ token, theme: "light", material: "solid" }));
    const page = await ctx.newPage();
    await page.goto(`${WEB}/execution/performance`, {
      waitUntil: "domcontentloaded",
      timeout: 90000,
    });
    await page.getByText("取证 性能计划（UI）").first().click({ timeout: 30000 });

    // ---------- ① 三个入参在界面上都是活的 ----------
    console.log("\n== ① 线程组的三个入参 ==");
    await page.getByRole("button", { name: "新增线程组" }).click();
    const dlg = page.locator('[role="dialog"]').first();
    await dlg.getByPlaceholder("如：基准压测").waitFor({ timeout: 20000 });
    await dlg.getByPlaceholder("如：基准压测").fill("取证 UI 压测");

    const durSlider = dlg.locator('input[type="range"][aria-label*="持续时间"]');
    ok(
      "持续时间滑块不是焊死的（min<max）",
      Number(await durSlider.getAttribute("min")) < Number(await durSlider.getAttribute("max")),
      `min=${await durSlider.getAttribute("min")} max=${await durSlider.getAttribute("max")}`
    );
    // 拖到最小档：键盘走真事件链，能证"拖得动"，不是只改了 DOM 属性
    await durSlider.focus();
    await page.keyboard.press("Home");
    await page.waitForTimeout(200);
    ok(
      `持续时间真能改到 ${DURATION}s（改前只能压 30s）`,
      (await durSlider.inputValue()) === String(DURATION),
      `value=${await durSlider.inputValue()}`
    );

    const usersSlider = dlg.locator('input[type="range"][aria-label*="并发数"]');
    await usersSlider.focus();
    await page.keyboard.press("End"); // 先顶到上限（100），用来验加压告警
    await page.waitForTimeout(200);
    const maxUsers = Number(await usersSlider.inputValue());
    ok("并发滑块能拖到上限（100）", maxUsers === 100, `value=${maxUsers}`);

    // ---------- ② 加压比持续时间长 → 当场告警 ----------
    console.log("\n== ② 加压跑不完的告警 ==");
    // 2026-09-08 起弹窗里有多个 number 输入（接口权重、目标 RPS），first() 会撞上
    // 权重输入——"每秒启动"按它专属的 label 定位（grid 布局里 label 在 input 之前）。
    const spawnInput = dlg.locator('div:has(> label:text-is("每秒启动")) >> input[type="number"]');
    await spawnInput.fill("1");
    await page.waitForTimeout(300);
    let text = (await dlg.innerText()).replace(/\s+/g, " ");
    ok(
      `${maxUsers} 并发 / 每秒 1 / 持续 ${DURATION}s：出现"压不到满并发"告警`,
      text.includes("这次压不到满并发"),
      text.slice(text.indexOf("按每秒启动"), text.indexOf("按每秒启动") + 120)
    );
    await page.screenshot({ path: `${OUT}group_modal_ramp_warning.png` });

    // 每秒启动填超出并发数的值 → 与后端同口径夹到并发数
    await spawnInput.fill("999");
    await page.waitForTimeout(300);
    ok(
      "每秒启动被夹到并发数（后端也 clamp 到 1..users，界面不许显示别的数）",
      (await spawnInput.inputValue()) === String(maxUsers),
      `value=${await spawnInput.inputValue()}`
    );
    text = (await dlg.innerText()).replace(/\s+/g, " ");
    ok("满加压后告警消失（不是一出现就赖着）", !text.includes("这次压不到满并发"));

    // ---------- ③ 界面填的参数真落到后端 ----------
    console.log("\n== ③ 参数落库并读回 ==");
    await usersSlider.focus();
    await page.keyboard.press("Home"); // 1
    for (let i = 1; i < USERS; i += 1) await page.keyboard.press("ArrowRight");
    await page.waitForTimeout(200);
    ok(`并发调到 ${USERS}`, (await usersSlider.inputValue()) === String(USERS),
      `value=${await usersSlider.inputValue()}`);
    await spawnInput.fill(String(SPAWN));
    await dlg.getByText("取证 压测目标（本机回声）").first().click();
    await page.screenshot({ path: `${OUT}group_modal_filled.png` });
    await dlg.getByRole("button", { name: "保存" }).click();

    const row = page.locator("text=取证 UI 压测").first();
    await row.waitFor({ timeout: 20000 });
    const groups = unwrap(
      await (await fetch(`${API}/perf/plans/${planId}/groups`, { headers: auth })).json()
    );
    const g = groups[0] || {};
    ok(
      "三个入参原样进了后端（不是弹窗里看着对而已）",
      g.users === USERS && g.spawn_rate === SPAWN && g.duration_sec === DURATION,
      JSON.stringify({ users: g.users, spawn_rate: g.spawn_rate, duration_sec: g.duration_sec })
    );
    const listText = (await page.locator("main").innerText()).replace(/\s+/g, " ");
    ok(
      "列表行上看得见每秒启动（页面没有编辑线程组的入口，看不见就只能靠猜）",
      listText.includes(`每秒启动 ${SPAWN}`),
      listText.slice(listText.indexOf("取证 UI 压测"), listText.indexOf("取证 UI 压测") + 90)
    );

    // ---------- ④ 真压一次，看指标区 ----------
    console.log(`\n== ④ 点「开始压测」（${USERS} 并发 × ${DURATION}s）==`);
    const before = echoHits;
    await page.getByRole("button", { name: "开始压测" }).first().click();
    await page.locator("[data-stat]").first().waitFor({ timeout: 120000 });
    await page.waitForTimeout(400);
    const stats = await page.locator("[data-stat]").allInnerTexts();
    console.log("  指标卡：" + stats.map((s) => s.replace(/\s+/g, " ")).join(" | "));
    ok("指标卡出数了（7 张）", stats.length === 7, `${stats.length} 张`);
    const totalCard = Number((stats[0] || "").replace(/[^\d.]/g, ""));
    ok("总请求数 > 0", totalCard > 0, String(totalCard));
    ok("目标侧真收到了这些请求（±3%）",
      Math.abs(echoHits - before - totalCard) / Math.max(totalCard, 1) <= 0.03,
      `回声侧 ${echoHits - before} vs 界面 ${totalCard}`);

    const meta = (await page.locator("main").innerText()).replace(/\s+/g, " ");
    ok("有「引擎」那一行", /引擎 \w+/.test(meta), (meta.match(/引擎 \S+/) || [""])[0]);
    ok("引擎是 locust（装了就不该静默降级）", meta.includes("引擎 locust"),
      (meta.match(/引擎 \S+/) || [""])[0]);
    ok(`加压那一行带上了每秒启动 ${SPAWN}`, meta.includes(`每秒启动 ${SPAWN}`),
      (meta.match(/持续 [^（]*（每秒启动 \d+）/) || [""])[0]);
    ok("加压 2s < 持续 5s，不该出现「加压未跑完」", !meta.includes("加压未跑完"));
    ok("没有降级提示（engine_note 为空）", !meta.includes("已降级 httpx"));
    ok("压测历史里出现了这一次", meta.includes("压测历史") && /TPS \d/.test(meta),
      (meta.match(/TPS [\d.]+ 平均 [\d.]+ms 错误率 [\d.]+%/) || [""])[0]);
    // 同一屏上的同一个数不许有两个口径：指标卡与「压测历史」渲染的是同一次压测的
    // 同一个字段，两边各写一个小数位数就会出现 8.5 和 8.52（本门禁抓到过）。
    // 这里按**字符串**比，位数漂了就红——按数值比会把 8.5 和 8.50 判成一样。
    const strip = (s, unit) => (s || "").replace(unit, "").trim();
    const card = [strip(stats[1], "req/s"), strip(stats[3], "ms"), strip(stats[5], "%")];
    const hist = meta.match(/TPS ([\d.]+) 平均 ([\d.]+)ms 错误率 ([\d.]+)%/) || [];
    ok(
      "指标卡与压测历史同口径（TPS / 平均响应 / 错误率，位数也要一样）",
      card[0] === hist[1] && card[1] === hist[2] && card[2] === hist[3],
      `卡 ${card.join(" / ")}  vs  历史 ${(hist.slice(1) || []).join(" / ")}`
    );
    await page.screenshot({ path: `${OUT}metrics_after_run.png`, fullPage: true });
    console.log(`  截图目录：${OUT}`);

    // ---------- ⑤ 点「查看报告」→ 新标签页出逐秒时序图 ----------
    // 后端 e2e 证了报告 HTML 落盘 + 自包含；这里钉的是**界面上点得到、点了真打开**：
    // 按钮走 window.open 开新标签，报告是自绘 SVG 时序图（RPS/响应时间/并发），
    // 汇总卡片与刚才那次压测同数（同一份 metrics 画出来的）。
    console.log("\n== ⑤ 性能报告（点「查看报告」→ 逐秒时序图）==");
    const reportBtn = page.locator("[data-perf-report]").first();
    await reportBtn.waitFor({ timeout: 20000 });
    const [report] = await Promise.all([ctx.waitForEvent("page"), reportBtn.click()]);
    await report.waitForLoadState("domcontentloaded");
    const rhtml = await report.content();
    const svgCount = (rhtml.match(/<svg/g) || []).length;
    ok("报告页真的打开了（新标签页）", /PRISM 性能报告/.test(rhtml));
    ok("报告画了时序图 + 分布图（≥5 张 SVG）", svgCount >= 5, `${svgCount} 张`);
    ok(
      "报告画了 RPS / 响应时间 / 并发用户三条时序",
      rhtml.includes("每秒请求数") && rhtml.includes("响应时间") && rhtml.includes("并发用户")
    );
    ok(
      "报告有分位分布 / 延迟分布 / 逐接口明细（不再只是几条曲线）",
      rhtml.includes("响应时间分位") && rhtml.includes("延迟分布") && rhtml.includes("逐接口明细")
    );
    ok(
      "报告汇总卡片的 TPS 与界面同一次压测同数",
      rhtml.includes("事务处理速度") && rhtml.includes(card[0]),
      `报告应含 TPS=${card[0]}`
    );
    ok("报告自包含（不引外链/CDN/脚本，可离线转发）",
      !/https?:\/\//.test(rhtml) && !rhtml.includes("<script"));
    await report.screenshot({ path: `${OUT}perf_report.png`, fullPage: true });
    await report.close();
  } finally {
    // ---------- 收尾：造的每一样都删掉 ----------
    console.log("\n== 收尾清理 ==");
    if (planId) {
      // 删计划连带线程组和压测结果（perf_results 在 SQLite 上不会自动级联）
      const r = await call("DELETE", `/perf/plans/${planId}`, token);
      ok("计划（含线程组、压测结果）删掉了", r.status === 200, `HTTP ${r.status}`);
    }
    if (apiId) {
      const r = await call("DELETE", `/design/apis/${apiId}`, token);
      ok(`接口资产 #${apiId} 删掉了`, r.status === 200, `HTTP ${r.status}`);
    }
    await browser.close();
    echo.close();
  }

  console.log("\n" + "=".repeat(60));
  console.log(fail.length ? `${fail.length} 项失败：\n  - ${fail.join("\n  - ")}` : "全部通过");
  process.exit(fail.length ? 1 : 0);
})();
