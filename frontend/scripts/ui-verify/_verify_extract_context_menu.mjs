/**
 * 调试页右键提取变量（§5.37）：界面生成的 JSONPath 必须**在运行时**被执行器认下来。
 *
 * 单测（jsonpath.test.ts + test_extractors.py 读同一份 cases.json）只能保证"字符串对得上"。
 * 这条门禁补上另一半：真在浏览器里右键一个字段，让后端拿这条表达式去真实响应上取一次值。
 * 生成器与消费者跨语言，中间还隔着一次 HTTP——两边各自全绿而线上取不到，正是这种缺口。
 *
 * 为此脚本自带一个回声服务（node http，127.0.0.1）：后端调试用的是
 * `httpx.AsyncClient(trust_env=False)`，不吃系统代理，所以本机地址真的能连通
 * （换成走代理的客户端会 502，且报文里写的是目标地址，很难看出是代理干的）。
 * 回声体故意带刺：键名自带点（`a.b` 必须走引号形式）、数组下标、以及一个响应头。
 *
 * 断言（9 条）：
 *   ① 发送后响应体渲染成可右键的树，每行带 data-jsonpath；
 *   ② 右键三个字段各点「提取为变量」，strip 里的 data-expr 分别是
 *      `$.data.access_token` / `$.data['a.b']` / `$.data.list[0].id`；
 *   ③ 再点一次发送：这三条在「提取结果」里全部命中，值是 token / dot / 7
 *      ——这一条才是"界面生成的写法后端认识"的运行时证据；
 *   ④ 响应头那一行右键提取，命中 `hv`（source=header）；
 *   ⑤ strip 里改名 → 「提取变量」页签同步（同一份 state，不是两份）；切回调试，
 *      本次响应与提取结果还在（调试页签常驻）；
 *   ⑥ 同一个字段右键提取两次，只得到一条提取器（变量表是 dict，同名会静默互相覆盖）；
 *   ⑦ 换成非 JSON 响应：没有树，原文视图右键能整段提取，且再发送时该条命中；
 *   ⑧ 菜单开着按 Esc：只关菜单，外层「新增接口」弹窗必须还在（两者的 Esc 监听都挂在
 *      document 冒泡，不吃掉就会连着关掉，填了一半的接口白填）；
 *   ⑨ 每次开菜单都量一遍矩形：不许出可视区（含用户姿态 1528x700）。
 *
 * 反向验证（2026-08-22 做过一次）：把 `jsonpath.ts` 里带点键的引号分支临时改成裸键
 * （`segmentToken` 的字符类去掉 `.`，`a.b` 就生成 `$.data.a.b`），三条断言依次变红——
 *   「带点的键生成的表达式不对 -> 实际 $.data.a.b」（生成层）
 *   「界面生成的表达式后端没取到 -> a_b 未命中：响应体里取不到 $.data.a.b」（运行时层）
 * 后一条才说明这条门禁在验方言，而不是在验"界面把自己生成的字符串又贴了一遍"。
 * 注意树上那三行是**按键名/表达式两种方式分开定位**的：带点的键按显示的键名找行、再单独断它的
 * `data-jsonpath`；早先用被测表达式当选择器，生成器一漂就只报 hover 超时 30s，看不出真因。
 *
 * 前置：前端 3066 + 后端 3088 都在跑，且至少有一个项目（否则「新增接口」是禁用的）。
 * 用法：node scripts/ui-verify/_verify_extract_context_menu.mjs
 */
import { chromium } from "playwright-core";
import { createServer } from "node:http";
import { mkdirSync } from "node:fs";
import { realToken, seedScript } from "./_auth.mjs";

const BASE = "http://localhost:3066";
const SHOTS = new URL("./shots_extract/", import.meta.url).pathname.replace(/^\//, "");
const ECHO_PORT = 3197;
const TOKEN_VALUE = "1d671ae259c2455fba5bec8ef92e0c3f";

const POSES = [
  // 1080 屏 125% 缩放：CSS 视口只剩 ~700px 高，弹窗里最容易把菜单挤出可视区
  { name: "用户姿态 1528x700（1080 屏 125% 缩放）", width: 1528, height: 700 },
  { name: "宽屏 1440x900", width: 1440, height: 900 },
];

let failed = 0;
const ok = (m, detail = "") => console.log("  ✓ " + m + (detail ? `  -> ${detail}` : ""));
const bad = (m, detail = "") => {
  console.log("  ✗ " + m + (detail ? `  -> ${detail}` : ""));
  failed += 1;
};

// ---- 回声服务 -------------------------------------------------------------
const ECHO_BODY = {
  code: 0,
  msg: "success",
  data: {
    access_token: TOKEN_VALUE,
    "a.b": "dot",
    list: [{ id: 7 }, { id: 9 }],
  },
};
const echo = createServer((req, res) => {
  if ((req.url || "").startsWith("/text")) {
    res.writeHead(200, { "Content-Type": "text/plain; charset=utf-8" });
    res.end("plain-body-42");
    return;
  }
  res.writeHead(200, {
    "Content-Type": "application/json; charset=utf-8",
    "X-Token": "hv",
  });
  res.end(JSON.stringify(ECHO_BODY));
});
await new Promise((resolve) => echo.listen(ECHO_PORT, "127.0.0.1", resolve));

// ---- 动作 ---------------------------------------------------------------
/** 开「新增接口」弹窗，填好地址，切到调试页签。 */
async function openDebug(page) {
  await page.goto(`${BASE}/design/apis`, { waitUntil: "domcontentloaded", timeout: 90000 });
  const create = page.getByRole("button", { name: "新增接口" }).first();
  await create.waitFor({ timeout: 60000 });
  // 项目列表落地前按钮是禁用的，点早了什么都不会发生
  for (let i = 0; i < 60 && (await create.isDisabled()); i += 1) await page.waitForTimeout(500);
  await create.click();
  // ApiEditorModal 是 dynamic import，等它自己的控件出现再填
  await page.getByPlaceholder("如：用户登录").waitFor({ timeout: 60000 });
  await page.getByPlaceholder("如：用户登录").fill("门禁-右键提取");
  await page.getByPlaceholder("/api/xxx").fill(`http://127.0.0.1:${ECHO_PORT}/json`);
  await page.getByRole("button", { name: "调试", exact: true }).click();
  await page.getByRole("button", { name: "发送" }).waitFor({ timeout: 30000 });
}

/** 点发送并等这一次的响应真的回来（DOM 上的旧结果会骗人）。 */
async function send(page) {
  const done = page.waitForResponse(
    (r) => r.url().includes("apis/debug") && r.request().method() === "POST",
    { timeout: 60000 }
  );
  await page.getByRole("button", { name: "发送" }).click();
  await done;
  await page.waitForTimeout(300);
}

/** 量开着的菜单：矩形必须整个落在可视区里。 */
async function menuRect(page) {
  return page.evaluate(() => {
    const el = document.querySelector('[role="menu"]');
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return {
      inside:
        r.left >= 0 && r.top >= 0 && r.right <= innerWidth + 1 && r.bottom <= innerHeight + 1,
      rect: [Math.round(r.left), Math.round(r.top), Math.round(r.right), Math.round(r.bottom)],
      viewport: [innerWidth, innerHeight],
      items: [...el.querySelectorAll('[role="menuitem"]')].map((b) => b.textContent.trim()),
    };
  });
}

/**
 * 右键 selector，返回菜单项文案（菜单保持打开）。
 *
 * 先 hover 再静置 350ms 不是凑时间：`ContextMenu` 任意滚动即关闭（capture），而 Playwright
 * 点击前会自己 `scrollIntoView`，那个 scroll 事件是**下一帧**才派发的——直接右键的话事件
 * 顺序是 contextmenu → 菜单开 → 迟到的 scroll → 菜单关，症状是 `[role=menu]` 等 15s 超时。
 * 让它先滚完、事件派发掉，右键才落在静止的页面上（真人右键的是自己已经看见的行，不带这一下）。
 */
async function openMenu(page, selector) {
  const target = typeof selector === "string" ? page.locator(selector).first() : selector;
  await target.hover();
  await page.waitForTimeout(350);
  await target.click({ button: "right" });
  await page.waitForSelector('[role="menu"]', { timeout: 15000 });
  const m = await menuRect(page);
  if (m && !m.inside) {
    bad("右键菜单跑出可视区", `rect=${m.rect} 视口=${m.viewport}`);
  }
  return m;
}

/** 右键 selector（字符串或 Locator）并点包含 needle 的那一项。 */
async function pick(page, selector, needle) {
  await openMenu(page, selector);
  await page.getByRole("menuitem", { name: needle }).first().click();
  await page.waitForTimeout(150);
}

/**
 * 按行上**显示的键名**定位一行——不经过 `data-jsonpath`。
 *
 * 用被测的表达式当选择器（`[data-jsonpath="$.data['a.b']"]`）等于用自己验自己：生成器一漂，
 * 门禁就"找不到那一行"超时 30s，报的是 hover timeout，看不出是方言错了。树的每一行是平的
 * （子节点是兄弟 div，不是嵌套），所以 hasText 不会把父行一起选中。
 */
const rowByKey = (page, key) =>
  page.locator("[data-json-tree] [data-json-row]").filter({ hasText: key }).first();

/** 展开树上某个容器节点（默认只展开到第 2 层）。 */
async function expand(page, expr) {
  const row = page.locator(`[data-json-row][data-jsonpath="${expr}"]`).first();
  await row.waitFor({ timeout: 15000 });
  const chevron = row.locator('button[aria-label="展开"]');
  if (await chevron.count()) await chevron.click();
  await page.waitForTimeout(120);
}

const stripExprs = (page) =>
  page.$$eval("[data-extract-strip] [data-extract-row]", (els) =>
    els.map((e) => e.getAttribute("data-expr"))
  );

const extractionRows = (page) =>
  page.$$eval("[data-extraction-row]", (els) =>
    els.map((e) => ({
      name: e.getAttribute("data-name"),
      ok: e.getAttribute("data-ok") === "1",
      text: e.innerText.replace(/\s+/g, " ").trim(),
    }))
  );

// ---- 主流程 -------------------------------------------------------------
const browser = await chromium.launch();
const token = await realToken();
mkdirSync(SHOTS, { recursive: true });

for (const pose of POSES) {
  console.log(`\n[${pose.name}]`);
  const ctx = await browser.newContext({ viewport: { width: pose.width, height: pose.height } });
  await ctx.addInitScript(seedScript({ token, theme: "dark", material: "solid" }));
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message.slice(0, 200)));
  const tag = `${pose.width}x${pose.height}`;

  try {
    await openDebug(page);
    await send(page);

    // ① 树渲染出来，每行带 data-jsonpath
    const paths = await page.$$eval("[data-json-tree] [data-json-row]", (els) =>
      els.map((e) => e.getAttribute("data-jsonpath"))
    );
    if (paths.length >= 5 && paths.includes("$.data.access_token"))
      ok(`响应体渲染成可右键的树（${paths.length} 行）`, paths.slice(0, 4).join(" "));
    else bad("树没渲染出来或缺 data-jsonpath", JSON.stringify(paths).slice(0, 200));

    // ② 三个字段各右键提取一次（list 默认折叠，先展开两层）
    await pick(page, '[data-json-row][data-jsonpath="$.data.access_token"]', "$.data.access_token");
    // 带点的键单独按键名定位并先断表达式：这条最容易漂（裸键会被后端切成两段）
    const dotted = rowByKey(page, "a.b");
    const dottedExpr = await dotted.getAttribute("data-jsonpath");
    if (dottedExpr === "$.data['a.b']") ok("带点的键走引号形式", dottedExpr);
    else bad("带点的键生成的表达式不对", `实际 ${dottedExpr} 期望 $.data['a.b']`);
    await pick(page, dotted, "提取为变量");
    await expand(page, "$.data.list");
    await expand(page, "$.data.list[0]");
    await pick(page, '[data-json-row][data-jsonpath="$.data.list[0].id"]', "$.data.list[0].id");

    // ④ 响应头那一行
    await pick(page, '[data-header-row][data-header="x-token"]', "提取为变量");

    const exprs = await stripExprs(page);
    // 响应头名是小写的：httpx 的 dict(resp.headers) 会把头名归一成小写，界面拿到的就是它
    const want = ["$.data.access_token", "$.data['a.b']", "$.data.list[0].id", "x-token"];
    if (JSON.stringify(exprs) === JSON.stringify(want))
      ok("strip 里四条表达式按后端方言生成", exprs.join(" | "));
    else bad("生成的表达式不对", `实际 ${JSON.stringify(exprs)} 期望 ${JSON.stringify(want)}`);

    await page.screenshot({ path: `${SHOTS}/extract-added-${tag}.png` });

    // ③④ 再发一次：这四条必须全部命中，值对得上
    await send(page);
    let rows = await extractionRows(page);
    const byName = Object.fromEntries(rows.map((r) => [r.name, r]));
    const expect = {
      access_token: TOKEN_VALUE,
      a_b: "dot",
      id: "7",
      x_token: "hv",
    };
    const miss = [];
    for (const [name, value] of Object.entries(expect)) {
      const row = byName[name];
      if (!row) miss.push(`${name} 这一行没出现`);
      else if (!row.ok) miss.push(`${name} 未命中：${row.text}`);
      else if (!row.text.includes(value)) miss.push(`${name} 取到的不是 ${value}：${row.text}`);
    }
    if (miss.length === 0)
      ok(`四条提取器在运行时全部命中（${rows.filter((r) => r.ok).length}/${rows.length}）`);
    else bad("界面生成的表达式后端没取到", miss.join(" / "));

    await page.screenshot({ path: `${SHOTS}/extract-verified-${tag}.png` });

    // ⑥ 同一个字段再提一次：不许多出一条
    await pick(page, '[data-json-row][data-jsonpath="$.data.access_token"]', "$.data.access_token");
    const again = await stripExprs(page);
    const dupes = again.filter((e) => e === "$.data.access_token").length;
    if (again.length === 4 && dupes === 1) ok("同字段右键两次仍只有一条提取器");
    else bad("重复右键加出了多条", `共 ${again.length} 条，其中同 expr ${dupes} 条`);

    // ⑤ strip 改名 → 「提取变量」页签同步；切回调试，本次结果还在
    const nameInput = page.locator("[data-extract-name]").first();
    await nameInput.fill("门禁改名");
    await page.getByRole("button", { name: "提取变量", exact: true }).click();
    const tabNames = await page.$$eval('input[placeholder="变量名，如 token"]', (els) =>
      els.map((e) => e.value)
    );
    if (tabNames.includes("门禁改名") && tabNames.length === 4)
      ok("strip 改名同步到「提取变量」页签（同一份 state）", tabNames.join(" | "));
    else bad("改名没同步或行数不对", JSON.stringify(tabNames));

    await page.getByRole("button", { name: "调试", exact: true }).click();
    await page.waitForTimeout(200);
    rows = await extractionRows(page);
    const treeStill = await page.locator("[data-json-tree] [data-json-row]").count();
    if (rows.length === 4 && treeStill > 0)
      ok("切走再切回，本次响应与提取结果都还在（调试页签常驻）");
    else bad("切页签把本次调试结果丢了", `提取结果 ${rows.length} 行，树 ${treeStill} 行`);

    // ⑦ 非 JSON 响应：只有原文视图，右键能整段提取
    await page.getByPlaceholder("/api/xxx").fill(`http://127.0.0.1:${ECHO_PORT}/text`);
    await send(page);
    const treeGone = (await page.locator("[data-json-tree]").count()) === 0;
    const rawSel = "[data-response-raw]";
    const rawText = (await page.locator(rawSel).first().innerText()).trim();
    const m = await openMenu(page, rawSel);
    // Esc 只关菜单，不许把整个「新增接口」弹窗一起关掉（填了一半的接口会没）
    await page.keyboard.press("Escape");
    await page.waitForTimeout(150);
    const menuGone = (await page.locator('[role="menu"]').count()) === 0;
    const modalStill = await page.getByRole("button", { name: "发送" }).isVisible();
    if (menuGone && modalStill) ok("Esc 只关右键菜单，弹窗还在");
    else bad("Esc 的落点不对", `菜单关了=${menuGone} 弹窗还在=${modalStill}`);

    if (treeGone && rawText === "plain-body-42" && m.items.some((t) => t.includes("整段原文")))
      ok("非 JSON 响应留在原文视图，右键可整段提取", m.items.join(" | "));
    else
      bad(
        "非 JSON 响应的落点不对",
        `树消失=${treeGone} 原文=${rawText.slice(0, 30)} 菜单=${JSON.stringify(m?.items)}`
      );

    await pick(page, rawSel, "整段原文");
    await send(page);
    rows = await extractionRows(page);
    const raw = rows.find((r) => r.name === "raw_body");
    if (raw && raw.ok && raw.text.includes("plain-body-42"))
      ok("整段原文那一条命中（source=raw）", raw.text.slice(0, 60));
    else bad("整段原文没命中", JSON.stringify(raw));

    await page.screenshot({ path: `${SHOTS}/extract-raw-${tag}.png` });

    if (errors.length) bad("页面报错", errors.join(" | "));
    else ok("无页面报错");
  } catch (e) {
    bad(`${pose.name} 取证失败`, String(e).slice(0, 400));
    await page.screenshot({ path: `${SHOTS}/extract-fail-${tag}.png` }).catch(() => {});
  }
  await ctx.close();
}

await browser.close();
echo.close();
console.log(failed === 0 ? "\n门禁通过" : `\n门禁未通过：${failed} 项`);
process.exit(failed === 0 ? 0 : 1);
