/**
 * HTML 报告（§3.14 / pytest-xhtml）的浏览器取证。
 *
 * 为什么这条非要用真浏览器验（五件事只有在浏览器里才成立）：
 *   1. **报告能打开**：报告文件在后端磁盘上，前端是 :3066。少了 next.config.js 里
 *      `/html-reports/:path*` 那条 rewrite，记录页那个外链就是个 404，而后端单测
 *      只能证明文件写出来了，证明不了链接能点。
 *   2. **中文用例名能读**：pytest-xhtml 把结果塞进 `data-jsonblob`，用例名在文件里
 *      是 \uXXXX（json.dumps 的默认行为），要靠页面 JS 的 JSON.parse 还原成中文。
 *      而 pytest 默认还会把测试项 id 里的中文**再转义一层**（转义进 id 本身），
 *      那一层 JSON.parse 解不开，页面上就是一串天书 —— 驱动里那个
 *      `disable_test_id_escaping` 就是关它的。文件字节里找不到中文是正常的，
 *      所以这条只能在**渲染后的 DOM** 里断言。
 *   3. **兜底页自报家门**：workers 大于 1 走线程池不经 pytest，报告是平台自绘的，
 *      页首必须写明「非 pytest-xhtml」，否则会被当成 pytest 产物读。
 *   4. **步骤明细/截图真的渲染出来了**：明细是以「附件」形态递给插件的，报告页的
 *      `app.js` 只渲染 `image` / `video` / `html` 三类，别的**静默丢弃**；而 base64
 *      图能不能真解出来（`naturalWidth > 0`）只有浏览器说得准 —— 后端单测最多证明
 *      那串字符进了文件，一个坏 PNG 的字节串一样能通过。
 *   5. **令牌明文不在页内**：报告是会被下载转发的单文件，Authorization 只许以打码
 *      形态出现。这条要按**整页 HTML**断言（含展开行、含 data-jsonblob），
 *      单测只能盯它自己造的那份数据。
 *
 * 造数：脚本自己建一条 UI 用例（显式截图 + 一个必失败的断言 → 触发失败自动截图）
 * 和一条接口用例（带 Authorization/参数/断言），跑完删掉。不依赖库里现有
 * 用例——现有用例有没有截图、带不带敏感头都不确定，断言就只能写软，等于没验。
 *
 * 前置：后端 3088 + 前端 3066 都在跑（UI 用例会真开 chromium 打 :3066/login）。
 * 用法：node _verify_xhtml_report.mjs
 * 截图：frontend/shots_xhtml/
 */
import { mkdirSync } from "node:fs";
import { chromium } from "playwright-core";
import { realToken, seedScript } from "./_auth.mjs";

const API = "http://127.0.0.1:3088/api/v1";
const WEB = "http://localhost:3066";
const SHOTS = "shots_xhtml";
const STAMP = Date.now().toString().slice(-6);

// 故意造一个够长（>12 位才会留前后 4 位）、够特征的令牌明文：报告里只许出现打码形态。
const TOKEN_PLAIN = `prismLeakProbe${STAMP}ZZZZ`;
const TOKEN_MASKED = `Bearer ${TOKEN_PLAIN.slice(0, 4)}****${TOKEN_PLAIN.slice(-4)}`;
// 必定对不上的标题：让 UI 用例最后一步稳定失败，用来验「失败自动截图」
const TITLE_MISS = `绝无此标题-${STAMP}`;
const UI_NAME = `报告明细取证-UI截图-${STAMP}`;
const API_NAME = `报告明细取证-接口-${STAMP}`;

/** 后端两种响应形状并存：projects/cases 直接回对象/数组，execution 那批回 {code,message,data}。 */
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

async function runExec(token, body) {
  return apiSend("POST", "/execution/run", token, body);
}

/** 建两条本轮专用的用例：UI（截图 + 必失败步骤）+ 接口（敏感头/参数/断言/提取）。 */
async function seedCases(token, projectId) {
  const ui = await apiSend("POST", "/design/cases", token, {
    project_id: projectId,
    name: UI_NAME,
    case_type: "ui",
    url: `${WEB}/login`,
    ui_steps: JSON.stringify([
      { action: "wait", value: "400", title: "等页面稳住" },
      { action: "screenshot", title: "显式截图" },
      // 失败自动截图必须落在一张「画得快」的页上。登录页那个 WebGL 场景开场动画一起来，
      // 无头 chromium 的帧率会掉到 ≈1.3 帧/秒（实测全页图要 13.3s），而截图必须等一帧
      // 新画面提交才返回 —— 贴着 15s 的截图预算跑，这条门禁就是个随机红灯。
      // 开场前（400ms 那张）反而是快的，所以显式截图留在登录页，必失败那步换到纯 JSON 页。
      { action: "goto", value: "http://127.0.0.1:3088/health", title: "换到轻量页" },
      { action: "expect_title", value: TITLE_MISS, timeout_ms: 1500, title: "必失败断言" },
    ]),
  });
  const api = await apiSend("POST", "/design/cases", token, {
    project_id: projectId,
    name: API_NAME,
    case_type: "api",
    method: "GET",
    // 打后端自己的 /health：不依赖外网，且稳定回 {"status":"ok"}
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

/** 读一条用例在报告里那个 tbody 的渲染结果（展开行里的东西也一并读出来）。 */
const readCaseTbody = (page, caseName) =>
  page.evaluate((name) => {
    const tb = [...document.querySelectorAll("#results-table tbody")].find((t) =>
      (t.textContent ?? "").includes(name)
    );
    if (!tb) return null;
    const img = tb.querySelector(".media-container__viewport img");
    const norm = (s) => (s ?? "").replace(/\s+/g, " ").trim();
    return {
      collapsed: tb.querySelector(".extras-row")?.classList.contains("hidden") ?? null,
      headers: [...tb.querySelectorAll(".atpd-st thead th")].map((th) => norm(th.textContent)),
      stepRows: tb.querySelectorAll(".atpd-st tbody tr.atpd-row").length,
      sections: [...tb.querySelectorAll(".atpd-sec > summary")].map((s) => norm(s.textContent)),
      detailText: norm(tb.querySelector(".atpd")?.innerText),
      // 展开行被 .hidden 藏起来时 innerText 会是空的，所以文本类断言另取 textContent
      detailRaw: norm(tb.querySelector(".atpd")?.textContent),
      imgSrcHead: (img?.getAttribute("src") ?? "").slice(0, 32),
      imgNaturalWidth: img?.naturalWidth ?? 0,
      imgOnScreen: !!img && img.getClientRects().length > 0,
      mediaName: norm(tb.querySelector(".media__name")?.textContent),
      mediaCounter: norm(tb.querySelector(".media__counter")?.textContent),
    };
  }, caseName);

/** 点一下用例名那格展开（passed 用例默认折叠，render_collapsed 默认就是 passed）。 */
async function expandCase(page, caseName) {
  const tb = page.locator("#results-table tbody").filter({ hasText: caseName }).first();
  await tb.locator(".collapsible td.col-testId").first().click();
  // 展开会触发整表 redraw（app.js 的 redraw()），旧句柄全失效，所以只能重新查
  await page.waitForTimeout(400);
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
  // 整轮 fixture-aborted，workers=1 就退不成真 pytest-xhtml 报告了）。新建一个干净项目跑，
  // 跑完连项目一起删（级联清掉用例/记录/报告/磁盘产物）。
  const project = await apiSend("POST", "/projects", token, {
    name: `HTML报告取证-${STAMP}`,
    description: "pytest-xhtml 浏览器取证专用，跑完即删",
  });
  const seeded = await seedCases(token, project.id);
  const caseIds = seeded.map((c) => c.id);
  console.log(`造数完成：新建项目 #${project.id}「${project.name}」下建了用例 ${caseIds.join(", ")}`);

  let browser;
  try {
    // ---- 造数据：同一批用例分别跑 workers=1 / workers=2 ----
    const single = await runExec(token, {
      name: `HTML报告取证-单线程-${STAMP}`,
      case_ids: caseIds,
      workers: 1,
    });
    const parallel = await runExec(token, {
      name: `HTML报告取证-并发-${STAMP}`,
      case_ids: caseIds,
      workers: 2,
    });
    console.log(
      `单线程 #${single.record_id}: engine=${single.engine} kind=${single.report_html_kind} url=${single.report_html}`
    );
    console.log(
      `并发   #${parallel.record_id}: engine=${parallel.engine} kind=${parallel.report_html_kind} url=${parallel.report_html}`
    );
    if (single.report_html_kind !== "xhtml") {
      fail.push(`workers=1 应该产出真 pytest-xhtml 报告，实际 kind=${single.report_html_kind}`);
    }
    if (parallel.report_html_kind !== "builtin") {
      fail.push(`workers=2 应该退到平台自绘，实际 kind=${parallel.report_html_kind}`);
    }

    browser = await chromium.launch();
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 960 } });
    await ctx.addInitScript(seedScript({ token, theme: "light", material: "solid" }));
    const page = await ctx.newPage();

    // ---- 1. 记录页：两行都要有外链，且来源写在 title 上 ----
    await page.goto(`${WEB}/execution/records`, { waitUntil: "networkidle" });
    await page.waitForSelector("table tbody tr");
    for (const [label, rec] of [["单线程", single], ["并发", parallel]]) {
      const row = page.locator("tbody tr", { hasText: `HTML报告取证-${label}-${STAMP}` }).first();
      if (!(await row.count())) {
        fail.push(`记录页找不到「${label}」那一行`);
        continue;
      }
      const link = row.locator(`a[href="${rec.report_html}"]`);
      if (!(await link.count())) {
        fail.push(`「${label}」那行没有报告外链（期望 href=${rec.report_html}）`);
        continue;
      }
      const title = (await link.first().getAttribute("title")) ?? "";
      console.log(`记录页「${label}」外链 title：${title}`);
      if (rec.report_html_kind === "builtin" && !title.includes("平台自绘")) {
        fail.push(`「${label}」是平台自绘却没在 title 里说明：${title}`);
      }
      if (rec.report_html_kind === "xhtml" && !title.includes("pytest-xhtml")) {
        fail.push(`「${label}」是 pytest-xhtml 产物却没在 title 里说明：${title}`);
      }
    }
    await page.screenshot({ path: `${SHOTS}/01-records-links.png`, fullPage: false });

    // ---- 2. 打开真 pytest-xhtml 报告：DOM 特征 + 中文用例名必须可读 ----
    const xhtmlRes = await page.goto(`${WEB}${single.report_html}`, { waitUntil: "networkidle" });
    if (xhtmlRes?.status() !== 200) {
      fail.push(`报告打不开：${single.report_html} → ${xhtmlRes?.status()}（next.config.js 的 rewrite 掉了？）`);
    }
    // 结果表是页面 JS 从 data-jsonblob 渲染出来的，等到有行再断言
    await page.waitForSelector("#results-table tbody tr", { timeout: 15_000 }).catch(() => {});
    const dom = await page.evaluate(() => ({
      markers: ["results-table", "head-title", "data-container", "environment-card"].filter(
        (id) => !!document.getElementById(id)
      ),
      title: document.getElementById("head-title")?.textContent ?? "",
      testIds: [...document.querySelectorAll(".col-testId")].map((td) => td.textContent?.trim() ?? ""),
      footer: document.body.innerText.includes("pytest-xhtml"),
    }));
    console.log(`报告 DOM 锚点：${dom.markers.join(", ")}`);
    console.log(`报告标题：${dom.title}`);
    console.log(`渲染出的测试项 id：${dom.testIds.join(" | ") || "(空)"}`);
    for (const id of ["results-table", "head-title", "data-container", "environment-card"]) {
      if (!dom.markers.includes(id)) fail.push(`报告里没有 #${id}，不像 pytest-xhtml 的产物`);
    }
    if (!dom.title.includes(`#${single.record_id}`)) {
      fail.push(`报告标题没带执行号（pytest_xhtml_report_title 钩子没生效）：${dom.title}`);
    }
    if (!dom.footer) fail.push("页脚没有 pytest-xhtml 署名");
    if (!dom.testIds.length) fail.push("结果表没渲染出任何测试项，报告是空的");
    else {
      const joined = dom.testIds.join(" ");
      // 这就是 id 转义没关掉时的症状：页面上直接显示 登录…
      if (/\\u[0-9a-f]{4}/i.test(joined)) {
        fail.push(`用例名被转义成码点了，页面上是天书：${joined}`);
      }
      if (!joined.includes("报告明细取证")) {
        fail.push(`报告里找不到本次造的用例名，报告可能不是这次执行的产物：${joined}`);
      }
    }

    // ---- 2a. UI 用例：步骤表 + 截图必须真渲染出来 ----
    // UI 用例是 failed，render_collapsed 默认只折叠 passed，所以它开箱就是展开的。
    // base64 图要等浏览器真解出来（complete && naturalWidth）才算数
    await page
      .waitForFunction(
        (name) => {
          const tb = [...document.querySelectorAll("#results-table tbody")].find((t) =>
            (t.textContent ?? "").includes(name)
          );
          const img = tb?.querySelector(".media-container__viewport img");
          return !!img && img.complete && img.naturalWidth > 0;
        },
        UI_NAME,
        { timeout: 20_000 }
      )
      .catch(() => {});
    const ui = await readCaseTbody(page, UI_NAME);
    if (!ui) fail.push(`报告里找不到 UI 用例「${UI_NAME}」那个 tbody`);
    else {
      console.log(
        `UI 明细：折叠=${ui.collapsed} 表头=[${ui.headers.join("/")}] 步骤行=${ui.stepRows} ` +
          `截图=${ui.imgSrcHead}… ${ui.imgNaturalWidth}px 媒体区=${ui.mediaName} ${ui.mediaCounter}`
      );
      if (ui.collapsed) fail.push("失败的 UI 用例默认应展开，实际是折叠的");
      for (const col of ["#", "步骤", "动作", "元素定位", "输入值", "耗时", "结果"]) {
        if (!ui.headers.includes(col)) fail.push(`UI 步骤表缺列「${col}」：${ui.headers.join("/")}`);
      }
      if (ui.stepRows < 4) fail.push(`UI 步骤表只有 ${ui.stepRows} 行，造了 4 步`);
      for (const token_ of ["screenshot", "expect_title", TITLE_MISS]) {
        if (!ui.detailRaw.includes(token_)) fail.push(`UI 明细里没有「${token_}」`);
      }
      if (!ui.sections.some((s) => s.startsWith("断言"))) {
        fail.push(`UI 明细里没有断言区：${ui.sections.join(" | ")}`);
      }
      if (!ui.imgSrcHead.startsWith("data:image/png;base64")) {
        fail.push(`截图不是内嵌 base64（单文件报告一挪机器就破图）：${ui.imgSrcHead || "(没有 img)"}`);
      }
      if (!(ui.imgNaturalWidth > 0)) {
        fail.push(`截图在浏览器里解不出来（naturalWidth=${ui.imgNaturalWidth}），页面上是破图`);
      }
      if (!ui.imgOnScreen) fail.push("截图元素在页面上不可见（媒体区被藏了？）");
      // 两张图：显式 screenshot 步骤 + 失败自动截图。计数器是唯一能证明后者生效的 DOM 证据
      if (!/2\s*\/\s*2|1\s*\/\s*2/.test(ui.mediaCounter)) {
        fail.push(`媒体区应有 2 张图（显式截图 + 失败自动截图），实际：${ui.mediaCounter || "(空)"}`);
      }
    }

    // ---- 2b. 接口用例：断言表在、提取变量在、令牌明文不在 ----
    await expandCase(page, API_NAME);
    const apiCase = await readCaseTbody(page, API_NAME);
    if (!apiCase) fail.push(`报告里找不到接口用例「${API_NAME}」那个 tbody`);
    else {
      console.log(
        `接口明细：折叠=${apiCase.collapsed} 表头=[${apiCase.headers.join("/")}] ` +
          `折叠区=[${apiCase.sections.join(" | ")}]`
      );
      if (apiCase.collapsed) fail.push("点了用例名却没展开（app.js 的 toggle 没接上？）");
      for (const col of ["方法", "URL", "状态码"]) {
        if (!apiCase.headers.includes(col)) {
          fail.push(`接口步骤表缺列「${col}」：${apiCase.headers.join("/")}`);
        }
      }
      for (const need of ["请求", "响应"]) {
        if (!apiCase.sections.includes(need)) {
          fail.push(`接口明细缺「${need}」折叠区：${apiCase.sections.join(" | ")}`);
        }
      }
      if (!apiCase.sections.some((s) => s.startsWith("断言"))) {
        fail.push(`接口明细没有断言表：${apiCase.sections.join(" | ")}`);
      }
      // 提取变量不在这条验：§5.35 起提取器单源于接口资产（apis.extractors），用例上挂的
      // extractors 刻意不读；报告对「提取的变量」段的渲染由 test_native_report 单测覆盖。
      for (const token_ of ["status_code", "127.0.0.1:3088/health", "probe"]) {
        if (!apiCase.detailRaw.includes(token_)) fail.push(`接口明细里没有「${token_}」`);
      }
      if (!apiCase.detailRaw.includes(TOKEN_MASKED)) {
        fail.push(`Authorization 没按打码形态渲染（期望 ${TOKEN_MASKED}）`);
      }
      if (!apiCase.detailRaw.includes("已打码")) fail.push("打码了却没标注「已打码」，读的人会以为那就是真值");
    }
    // 明文按**整页**断言：展开行、媒体区、data-jsonblob，一处都不许漏
    const pageHtml = await page.content();
    if (pageHtml.includes(TOKEN_PLAIN)) {
      fail.push(`令牌明文出现在报告页里（${TOKEN_PLAIN}）—— 报告是会被转发的单文件`);
    }
    await page.screenshot({ path: `${SHOTS}/02-xhtml-report.png`, fullPage: true });

    // ---- 3. 打开兜底页：必须自报家门，且明细与真报告同款 ----
    const builtinRes = await page.goto(`${WEB}${parallel.report_html}`, { waitUntil: "networkidle" });
    if (builtinRes?.status() !== 200) {
      fail.push(`兜底报告打不开：${parallel.report_html} → ${builtinRes?.status()}`);
    }
    const banner = await page.evaluate(
      () => document.querySelector(".rpt-banner")?.innerText.replace(/\s+/g, " ").trim() ?? ""
    );
    console.log(`兜底页横幅：${banner}`);
    if (!banner.includes("非 pytest-xhtml")) fail.push("兜底页没写明「非 pytest-xhtml」");
    if (!banner.includes("workers 大于 1")) fail.push("兜底页没写清这次为什么没有真报告");
    // 兜底页不该冒充 pytest 的产物：不能出现 pytest-xhtml 的 DOM 骨架
    const fakeMarkers = await page.evaluate(() =>
      ["results-table", "environment-card"].filter((id) => !!document.getElementById(id))
    );
    if (fakeMarkers.length) fail.push(`兜底页带了 pytest-xhtml 的骨架 #${fakeMarkers.join(" #")}，会被误认`);
    // 明细两边共用同一个渲染器：这页的截图走 /uploads URL（不是 base64），
    // 图要真能加载出来 —— 缺 next rewrite 或目录挪了都在这里现形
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
    const builtin = await page.evaluate(() => {
      const img = document.querySelector(".atpd-shot img");
      return {
        stepTables: document.querySelectorAll(".atpd-st").length,
        sections: [...document.querySelectorAll(".atpd-sec > summary")].map((s) =>
          (s.textContent ?? "").replace(/\s+/g, " ").trim()
        ),
        shotSrc: img?.getAttribute("src") ?? "",
        shotWidth: img?.naturalWidth ?? 0,
        text: (document.body.textContent ?? "").replace(/\s+/g, " ").trim(),
      };
    });
    console.log(
      `兜底页明细：步骤表=${builtin.stepTables} 张 截图=${builtin.shotSrc} ${builtin.shotWidth}px`
    );
    if (builtin.stepTables < 2) {
      fail.push(`兜底页该给两条用例各画一张步骤表，实际 ${builtin.stepTables} 张`);
    }
    if (!builtin.sections.some((s) => s.startsWith("断言"))) {
      fail.push(`兜底页没有断言表（两边渲染器漂了）：${builtin.sections.join(" | ")}`);
    }
    if (!builtin.shotSrc.startsWith("/uploads/")) {
      fail.push(`兜底页截图该直接用 /uploads URL（比 base64 轻），实际：${builtin.shotSrc || "(没有 img)"}`);
    }
    if (!(builtin.shotWidth > 0)) {
      fail.push(`兜底页截图加载不出来（naturalWidth=${builtin.shotWidth}）：${builtin.shotSrc}`);
    }
    if (builtin.text.includes(TOKEN_PLAIN)) fail.push("令牌明文出现在兜底页里");
    if (!builtin.text.includes(TOKEN_MASKED)) fail.push("兜底页的 Authorization 没渲染成打码形态");
    await page.screenshot({ path: `${SHOTS}/03-builtin-fallback.png`, fullPage: true });

    // ---- 4. 报告管理页：类型列 + 「收编」而不是「生成」----
    // 老执行记录（本轮之前跑的）压根没有 HTML 报告，弹窗必须就地说清为什么，
    // 而不是让按钮灰着不给理由 —— 这是本轮最容易做成"看起来能生成"的一处。
    const records = await apiGet("/execution/records", token);
    const stale = records.find((r) => !r.report_html);
    await page.goto(`${WEB}/execution/reports`, { waitUntil: "networkidle" });
    await page.getByRole("button", { name: /生成报告/ }).click();

    /** 读弹窗里那段说明：按内容筛，再取最短的那个节点 ——
     *  不这么挑会命中 Modal 的外层容器（innerText 里连页脚按钮一起，等于什么都没验）。 */
    const readHint = () =>
      page.evaluate(() =>
        [...document.querySelectorAll("div")]
          .map((d) => (d.innerText ?? "").replace(/\s+/g, " ").trim())
          .filter((t) => t.includes("平台原生报告"))
          .sort((a, b) => a.length - b.length)[0] ?? ""
      );
    // B3：平台原生报告是新的主入口——弹窗必须有「生成 HTML 报告」（只吃 logs、可事后生成、可重画）
    const genNative = page.getByRole("button", { name: /生成 HTML 报告/ });
    if (!(await genNative.count())) fail.push("生成弹窗没有「生成 HTML 报告」按钮（B3 平台原生报告入口）");
    // 「收编执行期报告」（原名「收编 HTML 报告」）只把执行期已落盘的 pytest-xhtml/兜底页登记进来
    const adopt = page.getByRole("button", { name: /收编执行期报告/ });
    if (!(await adopt.count())) fail.push("生成弹窗没有「收编执行期报告」按钮");

    if (stale) {
      await page.locator("select").first().selectOption(String(stale.id));
      const staleHint = await readHint();
      console.log(`没有报告的记录 #${stale.id} → ${staleHint || "(缺失)"}`);
      if (!staleHint.includes("补不出来")) {
        fail.push("选中没有 HTML 报告的记录时，弹窗没说清「事后补不出来」");
      }
      // 补不出来不是死路：必须就地指向「生成 HTML 报告」那条平台原生路径（B3 的立身之本）
      if (!staleHint.includes("生成 HTML 报告")) {
        fail.push("没有执行期报告时，弹窗没指向「生成 HTML 报告」这条平台原生出路");
      }
      if ((await adopt.count()) && !(await adopt.isDisabled())) {
        fail.push(`记录 #${stale.id} 没有 HTML 报告，收编按钮却是可点的`);
      }
    } else {
      console.log("（库里没有「无报告」的老记录，跳过这条断言）");
    }

    await page.locator("select").first().selectOption(String(single.record_id));
    const hint = await readHint();
    console.log(`有报告的记录 #${single.record_id} → ${hint || "(缺失)"}`);
    if (!hint.includes("不重新生成文件")) {
      fail.push("有报告时，弹窗没说清「收编」不等于「生成」");
    }
    if (await adopt.count()) {
      if (await adopt.isDisabled()) fail.push("这条记录明明有 HTML 报告，收编按钮却是禁用的");
      else {
        await adopt.click();
        await page.waitForTimeout(1200);
      }
    }
    await page.waitForSelector("table tbody tr");
    const typeCells = await page.evaluate(() =>
      [...document.querySelectorAll("tbody tr")]
        .slice(0, 3)
        .map((tr) => tr.children[1]?.textContent?.trim() ?? "")
    );
    console.log(`报告列表类型列前三行：${typeCells.join(" | ")}`);
    if (!typeCells.includes("pytest-xhtml")) {
      fail.push(`收编后类型列没出现 pytest-xhtml：${typeCells.join(" | ")}`);
    }
    await page.screenshot({ path: `${SHOTS}/04-reports-list.png`, fullPage: false });
  } catch (e) {
    fail.push(`异常：${e.message}`);
  } finally {
    await browser?.close();
    // 连项目一起删：级联清掉名下用例 / 执行记录 / 报告行 + 磁盘产物，不留取证残留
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
    `\n通过：workers=1 的真报告里步骤表/断言/两张截图（含失败自动截图）都渲染出来了，` +
      `令牌只以 ${TOKEN_MASKED} 形态出现；workers=2 退到平台自绘并自报家门，明细同款。截图在 ${SHOTS}/`
  );
})();
