/**
 * 平台原生 HTML 报告（§3.14 · B3）的浏览器取证。
 *
 * B3 的立身之本：pytest-xhtml 是执行期插件，报告只能在 pytest 跑时写盘，事后拿
 * `record.logs` 补不出来（并发/降级路径干脆没有）。native_report 只吃 logs、任何记录
 * 随时能生成、可重画——报告管理页点「生成 HTML 报告」就有。后端单测（test_native_report）
 * 已经把渲染钉死了，这条只验**只有在浏览器里才成立**的四件事：
 *
 *   1. **能生成、能打开**：点弹窗里「生成 HTML 报告」真会落一条 native_html 报告，且
 *      `/html-reports/record-N/native.html` 能在 :3066 打开（依赖 next.config.js 的
 *      rewrite）——后端单测只证明文件写出来了，证明不了这条链路通。
 *   2. **筛选脚本真的跑**：那段内联 `<script>` 按 data-filter 显隐卡片。点「失败」要能
 *      把通过用例藏起来、点「全部」再显回来——脚本注坏了（被 </script> 撕开、语法错）
 *      在文件字节里看不出来，只有浏览器执行了才知道。
 *   3. **截图走 /uploads 真能加载**：builtin 模式截图是 `<img src='/uploads/...'>`，
 *      要 `naturalWidth>0` 才算真渲染——缺 /uploads rewrite、目录挪了都在这里现形。
 *   4. **令牌只以打码形态出现**：报告是会被下载转发的单文件，按**整页**断言明文不在。
 *
 * 造数：自建一条 UI 用例（截图 + 必失败步骤 → 触发失败自动截图）和一条接口用例
 * （带 Authorization/参数/断言），跑一次 workers=1 拿到带 logs 的记录，跑完删用例。
 *
 * 前置：后端 3088 + 前端 3066 都在跑。
 * 用法：node _verify_native_report.mjs
 * 截图：frontend/shots_native/
 */
import { mkdirSync } from "node:fs";
import { chromium } from "playwright-core";
import { realToken, seedScript } from "./_auth.mjs";

const API = "http://127.0.0.1:3088/api/v1";
const WEB = "http://localhost:3066";
const SHOTS = "shots_native";
const STAMP = Date.now().toString().slice(-6);

// 够长（>12 位才留前后 4 位）、够特征的令牌明文：报告里只许出现打码形态
const TOKEN_PLAIN = `prismNativeProbe${STAMP}ZZZZ`;
const TOKEN_MASKED = `Bearer ${TOKEN_PLAIN.slice(0, 4)}****${TOKEN_PLAIN.slice(-4)}`;
const TITLE_MISS = `绝无此标题-${STAMP}`;
const UI_NAME = `原生报告取证-UI截图-${STAMP}`;
const API_NAME = `原生报告取证-接口-${STAMP}`;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** 后端两种响应形状并存：projects/cases 直接回对象/数组，execution/reports 那批回 {code,message,data}。 */
async function apiSend(method, path, token, body) {
  const res = await fetch(`${API}${path}`, {
    method,
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`${method} ${path} → ${res.status} ${await res.text()}`);
  const parsed = await res.json().catch(() => null);
  if (Array.isArray(parsed) || parsed === null) return parsed;
  return "data" in parsed && "code" in parsed ? parsed.data : parsed;
}
const apiGet = (path, token) => apiSend("GET", path, token);
const runExec = (token, body) => apiSend("POST", "/execution/run", token, body);

/** 建两条本轮专用的用例：UI（截图 + 必失败步骤）+ 接口（敏感头/参数/断言）。 */
async function seedCases(token, projectId) {
  const ui = await apiSend("POST", "/design/cases", token, {
    project_id: projectId,
    name: UI_NAME,
    case_type: "ui",
    url: `${WEB}/login`,
    ui_steps: JSON.stringify([
      { action: "wait", value: "400", title: "等页面稳住" },
      { action: "screenshot", title: "显式截图" },
      // 失败自动截图落在轻量 JSON 页上（登录页开场 WebGL 动画会把无头帧率拖垮）
      { action: "goto", value: "http://127.0.0.1:3088/health", title: "换到轻量页" },
      { action: "expect_title", value: TITLE_MISS, timeout_ms: 1500, title: "必失败断言" },
    ]),
  });
  const api = await apiSend("POST", "/design/cases", token, {
    project_id: projectId,
    name: API_NAME,
    case_type: "api",
    method: "GET",
    url: "http://127.0.0.1:3088/health",
    request: JSON.stringify({
      headers: { Authorization: `Bearer ${TOKEN_PLAIN}`, Accept: "application/json" },
      params: { probe: STAMP },
      body: null,
    }),
    assertions: JSON.stringify([{ type: "status_code", expected: 200 }]),
  });
  return [ui, api];
}

/** 点了「生成 HTML 报告」后，轮询报告列表拿到那条 native_html 的可访问 URL。
 *  用 API 读回而不是等页面 SWR 刷新：按钮的 onClick 若没接上，这里超时→报清楚的错，
 *  等于顺带验了「点按钮真的会生成」。 */
async function findNativeReport(token, recordId, tries = 25) {
  for (let i = 0; i < tries; i++) {
    const reports = await apiGet("/reports?limit=50", token);
    const hit = (reports ?? []).find(
      (r) => r.record_id === recordId && r.report_type === "native_html"
    );
    if (hit?.report_path) return hit;
    await sleep(300);
  }
  return null;
}

(async () => {
  mkdirSync(SHOTS, { recursive: true });
  const fail = [];
  const token = await realToken();
  if (token === "fake-dev-token") {
    console.log("后端没起（拿不到真 token），这条取证没法跑");
    process.exit(1);
  }

  // 专用抛弃式项目：库里现有项目可能挂了会话级夹具（round 41「不指定」环境下前置必失败，
  // 整轮 fixture-aborted、用例根本不跑），那样报告里既没截图也没接口令牌。新建一个干净项目，
  // 名下没有任何夹具，跑完连项目一起删（级联清掉用例/记录/报告/磁盘产物）。
  const project = await apiSend("POST", "/projects", token, {
    name: `原生报告取证-${STAMP}`,
    description: "native_report 浏览器取证专用，跑完即删",
  });
  const seeded = await seedCases(token, project.id);
  const caseIds = seeded.map((c) => c.id);
  console.log(`造数完成：新建项目 #${project.id}「${project.name}」下建了用例 ${caseIds.join(", ")}`);

  let browser;
  try {
    // ---- 造数据：跑一次，拿到带 logs 的执行记录（1 过 1 败 = 50%）----
    const rec = await runExec(token, {
      name: `原生报告取证-${STAMP}`,
      case_ids: caseIds,
      workers: 1,
    });
    console.log(`执行 #${rec.record_id}: engine=${rec.engine}`);

    // 通过率按记录里的真数算，别写死（万一接口用例没过，写死 50% 会红在无关处）
    const records = await apiGet("/execution/records", token);
    const mine = (records ?? []).find((r) => r.id === rec.record_id);
    const total = mine?.total ?? 2;
    const passed = mine?.passed ?? 1;
    const expectRate = total ? Math.round((passed * 100) / total) : 0;
    console.log(`记录 #${rec.record_id}: ${passed}/${total} 通过 → 期望通过率 ${expectRate}%`);

    browser = await chromium.launch();
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 960 } });
    await ctx.addInitScript(seedScript({ token, theme: "light", material: "solid" }));
    const page = await ctx.newPage();

    // ---- 1. 报告管理页：选中记录 → 弹窗里点「生成 HTML 报告」----
    await page.goto(`${WEB}/execution/reports`, { waitUntil: "networkidle" });
    await page.getByRole("button", { name: /生成报告/ }).click();
    await page.locator("select").first().selectOption(String(rec.record_id));

    // 弹窗说明必须就地说清这条路只吃日志、可随时重画（与「收编」区分开）
    const hint = await page.evaluate(() =>
      [...document.querySelectorAll("div")]
        .map((d) => (d.innerText ?? "").replace(/\s+/g, " ").trim())
        .filter((t) => t.includes("平台原生报告"))
        .sort((a, b) => a.length - b.length)[0] ?? ""
    );
    console.log(`弹窗说明：${hint || "(缺失)"}`);
    if (!hint.includes("执行日志")) fail.push("弹窗没说清「生成 HTML 报告」只按执行日志现画");
    if (!hint.includes("可重画") && !hint.includes("随时可生成")) {
      fail.push("弹窗没说清平台原生报告可随时生成、可重画");
    }

    const genBtn = page.getByRole("button", { name: /生成 HTML 报告/ });
    if (!(await genBtn.count())) {
      fail.push("生成弹窗没有「生成 HTML 报告」按钮");
    } else {
      if (await genBtn.isDisabled()) fail.push("选了记录，「生成 HTML 报告」却禁用着");
      else await genBtn.click();
    }

    // ---- 2. 报告真的落了库、URL 能读回 ----
    const report = await findNativeReport(token, rec.record_id);
    if (!report) {
      fail.push("点了「生成 HTML 报告」却没落出 native_html 报告（onClick 没接上？）");
    } else {
      console.log(`native 报告：#${report.id} → ${report.report_path}`);
      if (!report.report_path?.endsWith("/native.html")) {
        fail.push(`报告路径不像原生报告：${report.report_path}`);
      }

      // ---- 3. 打开报告：环形图 + 通过率 + 无兜底横幅 ----
      const res = await page.goto(`${WEB}${report.report_path}`, { waitUntil: "networkidle" });
      if (res?.status() !== 200) {
        fail.push(`原生报告打不开：${report.report_path} → ${res?.status()}（next rewrite 掉了？）`);
      }
      // 截图走 /uploads，要等浏览器真解出来（naturalWidth）才算数
      await page
        .waitForFunction(
          () => {
            const img = document.querySelector(".atpd-shot img");
            return !!img && img.complete && img.naturalWidth > 0;
          },
          null,
          { timeout: 15_000 }
        )
        .catch(() => {});

      const view = await page.evaluate(() => {
        const img = document.querySelector(".atpd-shot img");
        const norm = (s) => (s ?? "").replace(/\s+/g, " ").trim();
        return {
          hasSvg: !!document.querySelector("svg"),
          // 按元素的 stroke 属性判，别在 outerHTML 里搜 stroke='...'：浏览器序列化会把
          // 单引号统一改成双引号（后端单测读原文件才是单引号），搜单引号必然落空
          hasDonutArc: [...document.querySelectorAll("svg [stroke]")].some(
            (el) => (el.getAttribute("stroke") || "").toLowerCase() === "#18a66a"
          ),
          bodyText: norm(document.body.innerText),
          hasBanner: !!document.querySelector(".rpt-banner"),
          filters: [...document.querySelectorAll("[data-filter]")].map((b) => ({
            key: b.getAttribute("data-filter"),
            text: norm(b.textContent),
          })),
          shotSrc: img?.getAttribute("src") ?? "",
          shotWidth: img?.naturalWidth ?? 0,
          statuses: [...document.querySelectorAll("[data-status]")].map((d) => ({
            status: d.getAttribute("data-status"),
            open: d.hasAttribute("open"),
          })),
        };
      });
      console.log(
        `报告：svg=${view.hasSvg} 通过弧=${view.hasDonutArc} 横幅=${view.hasBanner} ` +
          `筛选=[${view.filters.map((f) => f.key).join("/")}] 截图=${view.shotSrc} ${view.shotWidth}px`
      );
      console.log(`卡片状态：${view.statuses.map((s) => `${s.status}${s.open ? "(开)" : ""}`).join(" ")}`);

      if (!view.hasSvg) fail.push("报告没画环形图（缺 svg）");
      if (passed > 0 && !view.hasDonutArc) fail.push("有通过用例却没画通过（绿）那段弧");
      if (!view.bodyText.includes("通过率")) fail.push("报告没写「通过率」");
      if (!view.bodyText.includes(`${expectRate}%`)) {
        fail.push(`报告通过率不是期望的 ${expectRate}%`);
      }
      // native 不冒充 pytest：既不带自报家门横幅，也不出现「非 pytest-xhtml」
      if (view.hasBanner) fail.push("原生报告带了兜底页那条「非 pytest-xhtml」横幅");
      if (view.bodyText.includes("非 pytest-xhtml")) fail.push("原生报告冒了 pytest 的名");

      // ---- 4. 筛选：计数在，点「失败」藏通过、点「全部」再显回来 ----
      const keys = view.filters.map((f) => f.key);
      for (const k of ["all", "failed"]) {
        if (!keys.includes(k)) fail.push(`筛选缺 data-filter='${k}'`);
      }
      if (passed > 0 && !keys.includes("passed")) fail.push("筛选缺 data-filter='passed'");
      const allChip = view.filters.find((f) => f.key === "all");
      if (allChip && !allChip.text.includes(String(total))) {
        fail.push(`「全部」筛选没带总数 ${total}：${allChip.text}`);
      }

      // 失败/错误默认展开，通过/跳过折起来
      for (const s of view.statuses) {
        if ((s.status === "failed" || s.status === "error") && !s.open) {
          fail.push(`${s.status} 用例没默认展开`);
        }
        if ((s.status === "passed" || s.status === "skipped") && s.open) {
          fail.push(`${s.status} 用例不该默认展开`);
        }
      }

      // 内联筛选脚本真的跑：点「失败」→ 通过卡片藏起来
      if (passed > 0 && keys.includes("failed") && keys.includes("passed")) {
        const visOf = (status) =>
          page.evaluate((st) => {
            const el = document.querySelector(`[data-status='${st}']`);
            if (!el) return "missing";
            return getComputedStyle(el).display === "none" ? "hidden" : "shown";
          }, status);

        await page.click("[data-filter='failed']");
        await page.waitForTimeout(150);
        const passedAfterFail = await visOf("passed");
        const failedAfterFail = await visOf("failed");
        if (passedAfterFail !== "hidden") fail.push(`点「失败」筛选没藏起通过用例（${passedAfterFail}）`);
        if (failedAfterFail !== "shown") fail.push(`点「失败」筛选把失败用例也藏了（${failedAfterFail}）`);

        await page.click("[data-filter='all']");
        await page.waitForTimeout(150);
        if ((await visOf("passed")) !== "shown") fail.push("点「全部」没把通过用例显示回来");
      } else {
        console.log("（这次没有 passed+failed 两态，跳过筛选显隐断言）");
      }

      // ---- 5. 截图走 /uploads 真加载 + 令牌只以打码形态出现 ----
      if (!view.shotSrc.startsWith("/uploads/")) {
        fail.push(`截图该直接用 /uploads URL，实际：${view.shotSrc || "(没有 img)"}`);
      }
      if (!(view.shotWidth > 0)) {
        fail.push(`截图在浏览器里解不出来（naturalWidth=${view.shotWidth}）：${view.shotSrc}`);
      }
      const pageHtml = await page.content();
      if (pageHtml.includes(TOKEN_PLAIN)) {
        fail.push(`令牌明文出现在原生报告里（${TOKEN_PLAIN}）—— 报告是会被转发的单文件`);
      }
      if (!pageHtml.includes(TOKEN_MASKED)) fail.push(`Authorization 没按打码形态渲染（期望 ${TOKEN_MASKED}）`);
      // 「已打码」标注也按整页 HTML 断言：它在接口用例（passed）里，默认折叠，
      // innerText 读不到折叠 <details> 里的字，只有 page.content() 看得见
      if (!pageHtml.includes("已打码")) fail.push("打码了却没标注「已打码」");

      await page.screenshot({ path: `${SHOTS}/01-native-report.png`, fullPage: true });
    }
  } catch (e) {
    fail.push(`异常：${e.message}`);
  } finally {
    await browser?.close();
    // 连项目一起删：级联清掉名下用例 / 执行记录 / 报告行 + 磁盘上的 native.html，
    // 不给用户的项目列表和报告列表留取证残留（gate 自己造的东西自己收干净）。
    await apiSend("DELETE", `/projects/${project.id}`, token).catch((e) =>
      console.log(`（清理项目 ${project.id} 失败，需手删：${e.message}）`)
    );
  }

  if (fail.length) {
    console.log("\n未通过：");
    for (const f of fail) console.log("  - " + f);
    process.exit(1);
  }
  console.log(
    `\n通过：点「生成 HTML 报告」落出 native_html 报告并能在 :3066 打开；环形图/通过率画出来了，` +
      `筛选脚本点「失败」藏通过、点「全部」显回；截图走 /uploads 真加载；令牌只以 ${TOKEN_MASKED} 形态出现。截图在 ${SHOTS}/`
  );
})();
