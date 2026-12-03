/**
 * 时间戳时区取证（§5.22）：页面上的「生成时间 / 创建时间」必须是**本机时区的当前口径**，
 * 而不是原始 ISO 串、也不是差 8 小时的值。
 *
 * 判据不写死绝对时间，而是**拿后端 API 的值当基准**：脚本自己 fetch 一遍列表接口，
 * 把 `created_at` 按本机时区渲染成期望串，再和页面单元格里的文字比。这样在任何 TZ 的机器上
 * 都成立，且能同时抓到两类回归：
 *   ① 单元格里出现 `T`（直接渲染 ISO 串——报障那一格原本就是这样）；
 *   ② 单元格时间与 API 值差 8 小时（后端丢了偏移量，或前端按本地解析 naive 串）。
 *
 * 顺带上传一个探针产物，断言"刚生成的东西显示的就是现在"——这条才是用户原话里的
 * 「不是当前的时间」。跑完删掉探针，不污染产物库。
 */
import { chromium } from "playwright-core";
import { realToken, seedScript } from "./_auth.mjs";

const API = "http://127.0.0.1:3088/api/v1";
const BASE = "http://localhost:3066";

/** 与 frontend/src/lib/utils.ts::formatDateTime 同口径（取证侧独立实现，才叫比对）。 */
function expectText(iso) {
  const hasZone = /(?:Z|z|[+-]\d{2}:?\d{2})$/.test(iso);
  return new Date(hasZone ? iso : `${iso}Z`).toLocaleString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

const results = [];
function check(name, ok, detail = "") {
  results.push({ name, ok, detail });
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${detail ? `  ${detail}` : ""}`);
}

async function apiGet(path, token) {
  const res = await fetch(`${API}${path}`, { headers: { Authorization: `Bearer ${token}` } });
  const body = await res.json();
  return Array.isArray(body) ? body : body?.data ?? [];
}

async function main() {
  const token = await realToken();
  if (token === "fake-dev-token") throw new Error("后端没起或登录失败，本脚本必须真数据");

  // --- 上传探针产物：证「刚生成的显示的就是现在」 ---
  const probeName = `_tz_probe_${Date.now()}.txt`;
  const form = new FormData();
  form.append("file", new Blob(["timezone forensics"], { type: "text/plain" }), probeName);
  const uploadedAt = new Date();
  const up = await fetch(`${API}/skills/artifacts/upload`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
    body: form,
  });
  check("探针产物上传成功", up.ok, `HTTP ${up.status}`);

  const artifacts = await apiGet("/skills/artifacts", token);
  const probe = artifacts.find((a) => a.filename === probeName);
  check("探针产物出现在列表接口里", !!probe);

  // 后端必须带偏移量：没有偏移量前端就只能猜，猜错就是 8 小时
  const withZone = artifacts.every((a) => !a.created_at || /(?:Z|[+-]\d{2}:?\d{2})$/.test(a.created_at));
  check("接口回的 created_at 都带时区偏移量", withZone, artifacts.map((a) => a.created_at).join(" | "));

  const probeDrift = probe?.created_at
    ? Math.abs(new Date(probe.created_at) - uploadedAt) / 1000
    : Infinity;
  check("探针产物的时间就是上传那一刻（差 < 60s）", probeDrift < 60, `${probeDrift.toFixed(0)}s`);

  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  await ctx.addInitScript(seedScript({ token }));
  const page = await ctx.newPage();

  // 页面 1：Skills 产物库（用户报障那一页）
  await page.goto(`${BASE}/ai/skills-artifacts`, { waitUntil: "domcontentloaded" });
  await page.waitForSelector(`tr:has-text("${probeName}")`, { timeout: 30000 });
  const probeRow = page.locator(`tr:has-text("${probeName}")`);
  const cells = await probeRow.locator("td").allInnerTexts();
  const timeCell = (cells[5] ?? "").trim();
  check("产物库时间格里没有原始 ISO 串（不含 T）", !timeCell.includes("T"), timeCell);
  check(
    "产物库时间格 = API 值按本机时区渲染",
    timeCell === expectText(probe.created_at),
    `页面「${timeCell}」 期望「${expectText(probe.created_at)}」`
  );
  const nowText = expectText(new Date().toISOString());
  check(
    "产物库时间格与「现在」同一天同一小时（即不差 8 小时）",
    timeCell.slice(0, 13) === nowText.slice(0, 13),
    `页面「${timeCell}」 现在「${nowText}」`
  );
  await page.screenshot({ path: "shots_timezone/skills-artifacts.png", fullPage: true });

  // 页面 2：执行记录里的报告页（另一处原本 new Date(x).toLocaleString 的地方）
  const reports = await apiGet("/reports?project_id=1", token);
  if (reports.length) {
    await page.goto(`${BASE}/execution/reports`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector("table tbody tr", { timeout: 30000 });
    const body = await page.locator("table tbody").innerText();
    const first = reports[0];
    check(
      "报告页时间列 = API 值按本机时区渲染",
      body.includes(expectText(first.created_at)),
      `期望「${expectText(first.created_at)}」`
    );
    await page.screenshot({ path: "shots_timezone/reports.png", fullPage: true });
  } else {
    console.log("SKIP  报告页（本机没有报告数据）");
  }

  // 页面 3：用例管理创建时间
  // 项目必须取 /projects 的**第一条**，不能写死 project_id=1：页面的默认项目就是
  // `projects?.[0]?.id`，而本机 /projects 回的第一条是 id=3。写死 1 会去比一批
  // 根本没渲染出来的用例，报出来是"渲染不对"，其实是取证脚本自己选错了项目。
  const projects = await apiGet("/projects", token);
  const defaultPid = projects[0]?.id;
  const cases = defaultPid ? await apiGet(`/design/cases?project_id=${defaultPid}`, token) : [];
  if (cases.length) {
    await page.goto(`${BASE}/design/cases`, { waitUntil: "domcontentloaded" });
    await page.waitForSelector("table tbody tr", { timeout: 30000 });
    const body = await page.locator("table tbody").innerText();
    check("用例页时间列没有原始 ISO 串", !/\d{4}-\d{2}-\d{2}T\d{2}:/.test(body));
    check(
      "用例页时间列 = API 值按本机时区渲染",
      cases.every((c) => body.includes(expectText(c.created_at))),
      `项目 ${defaultPid}，期望含 ${cases.map((c) => expectText(c.created_at)).join(" / ")}`
    );
    await page.screenshot({ path: "shots_timezone/cases.png", fullPage: true });
  } else {
    console.log("SKIP  用例页（本机没有用例数据）");
  }

  // 页面 4：性能测试「压测历史」的时间
  // 补这一页的原因：§5.22 改了它（`formatDateTime(r.created_at)`）却没给它断言，
  // 于是我在交付说明里把它连同另两页一起说成"还差 8 小时"，没有断言就没有反驳的依据。
  //
  // 数据不在默认项目下：页面默认选 `projects[0]`（本机是 id=3，压测结果 0 条），
  // 所以必须先按 API 找出"真有压测结果"的那个项目再切过去 —— 直接开页面断言会落在
  // 空的历史列表上，`every` 对空数组恒真，白赚一条 PASS。
  let perfHit = null;
  for (const p of projects) {
    for (const plan of await apiGet(`/perf/plans?project_id=${p.id}`, token)) {
      const rs = await apiGet(`/perf/plans/${plan.id}/results`, token);
      if (rs.length) {
        perfHit = { project: p, plan, results: rs };
        break;
      }
    }
    if (perfHit) break;
  }
  if (perfHit) {
    await page.goto(`${BASE}/execution/performance`, { waitUntil: "domcontentloaded" });
    // 第一个 <select> 是页头的项目选择器（第二个是计划详情里的环境选择器，要等计划渲染出来才有）
    await page.locator("select").first().waitFor({ timeout: 30000 });
    await page.locator("select").first().selectOption(String(perfHit.project.id));
    const card = page.locator('h4:has-text("压测历史")').locator("..");
    await card.waitFor({ timeout: 30000 });
    const histText = (await card.innerText()).replace(/\s+/g, " ");
    // 页面只渲染前 5 条（`results.slice(0, 5)`），断言范围跟它对齐
    const shown = perfHit.results.slice(0, 5);
    check("压测历史没有原始 ISO 串", !/\d{4}-\d{2}-\d{2}T\d{2}:/.test(histText), histText.slice(0, 120));
    check(
      "压测历史时间 = API 值按本机时区渲染",
      shown.every((r) => histText.includes(expectText(r.created_at))),
      `项目 ${perfHit.project.id} / 计划 ${perfHit.plan.id}，期望含 ${shown
        .map((r) => expectText(r.created_at))
        .join(" / ")}`
    );
    await page.screenshot({ path: "shots_timezone/performance.png", fullPage: true });
  } else {
    console.log("SKIP  性能测试页（本机没有任何压测结果数据）");
  }

  await browser.close();

  // 清理探针，别把取证垃圾留在产物库里
  if (probe) {
    const del = await fetch(`${API}/skills/artifacts/${probe.id}`, {
      method: "DELETE",
      headers: { Authorization: `Bearer ${token}` },
    });
    check("探针产物已清理", del.ok, `HTTP ${del.status}`);
  }

  const failed = results.filter((r) => !r.ok);
  console.log(`\n${results.length - failed.length}/${results.length} 通过`);
  if (failed.length) {
    console.log("失败项：\n" + failed.map((f) => `  - ${f.name} ${f.detail}`).join("\n"));
    process.exit(1);
  }
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
