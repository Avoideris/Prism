/**
 * 接口管理「新增接口」入口取证（§5.44 下半）。
 *
 * 报障原话：「接口管理也新增一个新增接口的入口」。右上角工具条那颗按钮本来就有，
 * 所以真正缺的是另外两条路：
 *
 *   · 接口列表**空态**只有一句话，人正卡在"我该往哪点"的时候页面上一个可点的都没有；
 *   · 想把接口建到某个模块下，此前**只有右键菜单**一条路——而右键是学来的、不是看来的
 *     （模块行上那个 `group` 类当时全文件没有一个 `group-hover` 消费者：
 *      悬停入口是设计过、没做出来）。
 *
 * 钉这五件事：
 *
 *   ① 工具条「新增接口」开出来的是「新增接口」弹窗（不是编辑态）
 *   ② 空态里有「新增接口」＋「导入」两颗按钮，点了真开弹窗
 *   ③ 模块行的 ＋ 平时 opacity:0、悬停变 1；键盘 Tab 停上去时也现形（不是只喂鼠标）
 *   ④ 三条路都把**当前模块**带进弹窗的「所属模块」（在「登录」上点，就落在「登录」里）
 *   ⑤ 回归：右键「在此新建接口」原先自己拼了一遍 setEditApi/setForm/setOpen，
 *      绕过 openApiModal，于是 headers/body/断言/提取器/前置**还留着上一个打开过的接口的值**。
 *      这里先打开一个带 headers 和 body 的真接口、关掉、再新建，断言那些值没跟过来。
 *
 * 只读不造数：本脚本不建、不删任何接口或模块，所以没有清理段。
 *
 * 前置：前端 3066 + 后端 3088 都在跑，库里至少一个项目、该项目下至少一个模块、
 *       且至少有一个接口带 headers 或 body（⑤ 的靶子；没有就跳过 ⑤ 并明说）。
 * 用法：node scripts/ui-verify/_verify_api_entry.mjs
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { realToken, seedScript } from "./_auth.mjs";

const WEB = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";
const OUT = new URL("./shots_apientry/", import.meta.url).pathname.replace(/^\//, "");

const fail = [];
// detail 只在失败时打（通过时那一大段面板/列表文字会把日志刷没）
const ok = (label, cond, detail = "") => {
  console.log((cond ? "  [OK]   " : "  [FAIL] ") + label + (!cond && detail ? `  -> ${detail}` : ""));
  if (!cond) fail.push(label);
};
const unwrap = (b) =>
  Array.isArray(b) ? b : b?.items || b?.data?.items || (Array.isArray(b?.data) ? b.data : []);
const flat = (s) => s.replace(/\s+/g, " ").trim();

(async () => {
  mkdirSync(OUT, { recursive: true });
  const token = await realToken();
  const auth = { Authorization: `Bearer ${token}` };

  const projects = unwrap(await (await fetch(`${API}/projects`, { headers: auth })).json());
  if (!projects.length) {
    console.log("库里一个项目都没有，先建一个项目再跑本门禁。");
    process.exit(1);
  }
  // 页面的项目下拉默认取 projects[0]
  const pid = projects[0].id;
  const modules = unwrap(
    await (await fetch(`${API}/design/modules?project_id=${pid}`, { headers: auth })).json()
  );
  const apis = unwrap(
    await (await fetch(`${API}/design/apis?project_id=${pid}`, { headers: auth })).json()
  );
  console.log(`项目 #${pid} ${projects[0].name}    模块 ${modules.length} 个，接口 ${apis.length} 个`);
  if (!modules.length) {
    console.log("该项目下没有模块，③④ 测不了（先建一个模块）。");
    process.exit(1);
  }
  const mod = modules[0];
  // ⑤ 的靶子：优先挑同时带 headers 和 body 的（两个页签都能验），退一步只要有 body
  const hasHeaders = (a) => !!a.headers && a.headers.length > 2;
  const hasBody = (a) => !!a.body && a.body.length > 2;
  const dirty =
    apis.find((a) => hasHeaders(a) && hasBody(a)) ?? apis.find((a) => hasHeaders(a) || hasBody(a));
  const ungrouped = apis.filter((a) => !a.module_id).length;
  console.log(`  模块靶子：#${mod.id}「${mod.name}」    未分组接口 ${ungrouped} 个`);

  const browser = await chromium.launch();
  try {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await ctx.addInitScript(seedScript({ token, theme: "light", material: "solid" }));
    const page = await ctx.newPage();
    await page.goto(`${WEB}/design/apis`, { waitUntil: "domcontentloaded", timeout: 60000 });
    await page.getByRole("button", { name: "新增接口" }).first().waitFor({ timeout: 30000 });

    const dlg = () => page.locator('[role="dialog"]').filter({ hasText: "所属模块" }).first();
    /** 关弹窗走「取消」——Esc 也行，但取消是人真会点的那颗。 */
    async function closeDlg() {
      await dlg().getByRole("button", { name: "取消" }).click();
      await page.waitForTimeout(400);
    }
    /** 弹窗里「所属模块」下拉当前选中的值（"" = 未分组）。 */
    const moduleValue = () =>
      dlg()
        .locator("select")
        .filter({ hasText: "未分组" })
        .first()
        .inputValue();

    /** 弹窗里的全部文字 ＋ 全部输入框的值。
     *
     *  只用 innerText 会漏掉 input/textarea 的 value——Headers 是 KV 输入行、
     *  Body 是一个 textarea，两者的内容一个字都不在 innerText 里。⑤ 那组"没带残留"
     *  的断言要是只看 innerText，就会因为"哪儿都找不到"而恒绿；本脚本第一版正是这样，
     *  被同组的"靶子有效"正向断言当场按住（见 §5.44 那条：门禁必须有正向对照）。 */
    async function dlgAll() {
      const shown = flat(await dlg().innerText());
      const values = await dlg()
        .locator("input, textarea")
        .evaluateAll((els) => els.map((el) => el.value).join("  "));
      return `${shown}  ${flat(values)}`;
    }

    // ---------- ① 工具条 ----------
    await page.getByRole("button", { name: "新增接口" }).first().click();
    await dlg().waitFor({ timeout: 30000 });
    let text = flat(await dlg().innerText());
    ok("① 工具条开出的是「新增接口」弹窗", text.includes("新增接口"), text.slice(0, 160));
    ok("① 不是编辑态", !text.includes("编辑接口"), text.slice(0, 160));
    await page.screenshot({ path: `${OUT}entry_toolbar.png` });
    await closeDlg();

    // ---------- ② 空态 ----------
    // 未分组通常是空的；万一库里有未分组接口，就用一个搜不到的关键词把列表清空
    await page.locator('[role="treeitem"]').filter({ hasText: "未分组" }).first().click();
    await page.waitForTimeout(500);
    if (ungrouped > 0) {
      await page.getByPlaceholder("搜索接口").fill("zzz-库里不会有这个接口");
      await page.waitForTimeout(500);
    }
    const emptyText = flat(await page.locator("main, body").first().innerText());
    ok("② 空态里出现「暂无接口」/「没有匹配」的说明", /暂无接口|没有匹配/.test(emptyText), emptyText.slice(0, 200));
    // 空态里的按钮：工具条那颗也叫「新增接口」，所以按 count 认——空态有 action 时页面上是两颗
    const addBtns = page.getByRole("button", { name: "新增接口" });
    ok("② 空态给了「新增接口」按钮（页面上因此有两颗同名按钮）", (await addBtns.count()) === 2, `${await addBtns.count()} 颗`);
    ok("② 空态也给了「导入」", (await page.getByRole("button", { name: "导入" }).count()) >= 1);
    await page.screenshot({ path: `${OUT}entry_empty.png` });
    await addBtns.last().click();
    await dlg().waitFor({ timeout: 30000 });
    ok("② 空态按钮真能开弹窗", flat(await dlg().innerText()).includes("新增接口"));
    await closeDlg();
    if (ungrouped > 0) {
      await page.getByPlaceholder("搜索接口").fill("");
      await page.waitForTimeout(400);
    }

    // ---------- ③ 模块行悬停 ＋ ----------
    const row = page.locator('[role="treeitem"]').filter({ hasText: mod.name }).first();
    const plus = page.locator(`[data-new-api-in-module="${mod.id}"]`);
    ok("③ 模块行上有「在此新建接口」按钮", (await plus.count()) === 1, `${await plus.count()} 个`);

    const opacity = () => plus.evaluate((el) => getComputedStyle(el).opacity);
    // 先把鼠标挪到无关处，确保不是上一步顺手悬停出来的
    await page.mouse.move(1400, 850);
    await page.waitForTimeout(400);
    ok("③ 平时不现形（opacity 0）", (await opacity()) === "0", await opacity());

    await row.hover();
    await page.waitForTimeout(500); // transition-opacity
    ok("③ 悬停模块行后现形（opacity 1）", (await opacity()) === "1", await opacity());
    await page.screenshot({ path: `${OUT}entry_hover_plus.png` });

    // 键盘可达：行本身 tabIndex=0，行内唯一可聚焦的就是这颗 ＋，所以 focus 行再按一次 Tab
    // 就该停在它上面。用真实按键而不是 el.focus()——:focus-visible 认的是"上一次交互是键盘"。
    await page.mouse.move(1400, 850);
    await page.waitForTimeout(300);
    await row.evaluate((el) => el.focus());
    await page.keyboard.press("Tab");
    await page.waitForTimeout(400);
    const focused = await plus.evaluate((el) => el === document.activeElement);
    ok("③ Tab 能停在这颗 ＋ 上", focused);
    ok("③ 键盘聚焦时同样现形（focus-visible）", (await opacity()) === "1", await opacity());
    await page.screenshot({ path: `${OUT}entry_focus_plus.png` });

    // ---------- ④ 带着模块建 ----------
    await row.hover();
    await plus.click();
    await dlg().waitFor({ timeout: 30000 });
    text = flat(await dlg().innerText());
    ok("④ 悬停 ＋ 开的是「新增接口」", text.includes("新增接口") && !text.includes("编辑接口"), text.slice(0, 160));
    ok("④ 所属模块预选了该模块", (await moduleValue()) === String(mod.id), `${await moduleValue()} vs ${mod.id}`);
    await page.screenshot({ path: `${OUT}entry_module_preselected.png` });
    await closeDlg();

    // 右键那条路同一个结果
    await row.click({ button: "right" });
    await page.locator('[role="menu"]').first().waitFor({ timeout: 10000 });
    await page.getByRole("menuitem", { name: "在此新建接口" }).click();
    await dlg().waitFor({ timeout: 30000 });
    ok("④ 右键「在此新建接口」也预选了该模块", (await moduleValue()) === String(mod.id), await moduleValue());
    await closeDlg();

    // ---------- ⑤ 回归：新建态不许带上一个接口的残留 ----------
    if (!dirty) {
      console.log("  [SKIP] ⑤ 库里没有带 headers/body 的接口，残留回归这一节没有靶子");
    } else {
      /** 从 JSON 里挑一个够独特、空表单里绝不可能出现的字符串当靶子值。 */
      const pick = (raw, fn) => {
        try {
          return fn(JSON.parse(raw)) ?? null;
        } catch {
          return null;
        }
      };
      const headerNeedle = dirty.headers ? pick(dirty.headers, (rows) => rows?.[0]?.key) : null;
      const bodyNeedle = dirty.body
        ? pick(dirty.body, (obj) => {
            // 取最长的那个字符串值：越长越不可能在别处偶然出现（"admin" 这种词页面上到处有）
            const vals = Object.values(obj ?? {}).filter((v) => typeof v === "string" && v.length >= 4);
            vals.sort((a, b) => b.length - a.length);
            return vals[0];
          })
        : null;
      console.log(
        `  ⑤ 靶子接口 #${dirty.id}「${dirty.name}」  headers 关键字=${headerNeedle}  body 关键字=${bodyNeedle}`
      );

      // 先切回「全部接口」，把靶子接口打开一次
      await page.locator('[role="treeitem"]').filter({ hasText: "全部接口" }).first().click();
      await page.waitForTimeout(500);
      await page
        .locator("tr")
        .filter({ hasText: dirty.name })
        .first()
        .getByRole("button", { name: "编辑" })
        .click();
      await dlg().waitFor({ timeout: 30000 });
      ok("⑤ 先打开的是编辑态（靶子已装载）", flat(await dlg().innerText()).includes("编辑接口"));
      // 页签按钮要 exact：Headers 页签为空时页面上还有「添加Headers」「暂无Headers，点击添加第一行」
      if (headerNeedle) {
        await dlg().getByRole("button", { name: "Headers", exact: true }).click();
        await page.waitForTimeout(300);
        ok("⑤ 编辑态里确实有 headers（靶子有效）", (await dlgAll()).includes(headerNeedle), headerNeedle);
      }
      if (bodyNeedle) {
        await dlg().getByRole("button", { name: "Body", exact: true }).click();
        await page.waitForTimeout(600);
        ok("⑤ 编辑态里确实有 body（靶子有效）", (await dlgAll()).includes(bodyNeedle), bodyNeedle);
      }
      await page.screenshot({ path: `${OUT}entry_dirty_source.png` });
      await closeDlg();

      // 再用右键那条路新建（原先出问题的正是这条）
      await row.click({ button: "right" });
      await page.locator('[role="menu"]').first().waitFor({ timeout: 10000 });
      await page.getByRole("menuitem", { name: "在此新建接口" }).click();
      await dlg().waitFor({ timeout: 30000 });
      ok("⑤ 新建态标题是「新增接口」", flat(await dlg().innerText()).includes("新增接口"));
      ok("⑤ 接口名称是空的", (await dlg().getByPlaceholder("如：用户登录").inputValue()) === "");
      ok("⑤ 路径是空的", (await dlg().getByPlaceholder("/api/xxx").inputValue()) === "");
      if (headerNeedle) {
        await dlg().getByRole("button", { name: "Headers", exact: true }).click();
        await page.waitForTimeout(300);
        text = await dlgAll();
        ok(`⑤ Headers 里没带上一个接口的「${headerNeedle}」`, !text.includes(headerNeedle), text.slice(0, 240));
      }
      if (bodyNeedle) {
        await dlg().getByRole("button", { name: "Body", exact: true }).click();
        await page.waitForTimeout(600);
        text = await dlgAll();
        ok(`⑤ Body 里没带上一个接口的「${bodyNeedle}」`, !text.includes(bodyNeedle), text.slice(0, 240));
      }
      await page.screenshot({ path: `${OUT}entry_no_stale_state.png` });
      await closeDlg();
    }
    console.log(`  截图目录：${OUT}`);
  } finally {
    await browser.close();
  }

  console.log("\n" + "=".repeat(60));
  console.log(fail.length ? `${fail.length} 项失败：\n  - ${fail.join("\n  - ")}` : "全部通过");
  process.exit(fail.length ? 1 : 0);
})();
