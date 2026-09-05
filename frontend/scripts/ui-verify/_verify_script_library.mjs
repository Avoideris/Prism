/**
 * 脚本模板「维护入口」取证（§5.48）。
 *
 * 报障原话：「接口管理，前置条件缺少脚本列表维护，正常可以新增/删除/编辑」。
 * 后端四条路由（GET/POST/PUT/DELETE /design/scripts）一直是活的，脚本库那个弹窗
 * 也早就写好了完整 CRUD——缺的只是**入口**：接口编辑器的「前置条件」页里那张
 * 「脚本列表」卡只有「引入」，想改模板得去用例管理页，而那意味着先关掉这个接口
 * 编辑器（接口的表单全在弹窗 state 里），没保存的改动一起没。
 *
 * 这里钉的几件事：
 *
 *   ① 接口管理 → 新增接口 → 前置条件，有「管理」入口，点开就是脚本库（弹窗套弹窗）
 *   ② 套上去的那层没被裁：脚本库面板**不是**接口编辑器面板的后代（portal 到 body）。
 *      玻璃档下 `[data-surface="overlay"]` 带 `backdrop-filter`，它会给 `position:fixed`
 *      的后代新建包含块——留在声明处渲染，内层弹窗就按外层面板定位、再被外层的
 *      `overflow-hidden` 裁掉。所以全程用**玻璃档**跑（最坏姿态），并用"两层面板宽度
 *      相等"当判据：两个都是 max-w-3xl，被裁进外层时内层会窄一圈（少掉外层的内边距）。
 *   ③ 新增：真的落库，列表里出现，且不许冒出错误条
 *   ④ 编辑：改名真的走 PUT，列表里换成新名字、旧名字没了
 *   ⑤ 失败会说话：以前两条 CRUD 出口写的是 `alert(e instanceof Error ? e.message : "未知错误")`
 *      ——拦截器 reject 的是**后端响应体**（普通对象，不是 Error），所以永远只显示
 *      「未知错误」，后端说清楚的原因全被吃掉；且 alert 关掉就没了下文。
 *      这一节把 POST 的响应换成**真机 404 的信封原文**（下面 probe 现取），验错误条
 *      显示的是后端原话。造响应只是为了稳定复现失败，信封形状不是我编的。
 *   ⑥ Esc 只关最上面那层：接口名称填了字 → 开脚本库 → Esc → 脚本库关了，接口编辑器
 *      还在、名称一个字没丢。正向对照：再按一次 Esc，接口编辑器真的关得掉
 *      （否则"第一次没关外层"可能只是 Esc 整体失效）。
 *   ⑦ 只读那张卡跟着刷新：关掉脚本库，「脚本列表」里就有刚建的这条，点「引入」代码
 *      真的进主编辑器——新建的模板马上能用，这才算闭环。
 *   ⑧ 用例详情页（`/design/cases/{id}` 的「前置条件」）也有同一个入口：以前只有用例
 *      **列表**页的工具栏能开脚本库，而写前置脚本恰恰是在详情页做的事。
 *   ⑨ 删除：在 ⑧ 那个入口里真的删掉，列表里没了、后端也查不到了。
 *
 * 造数：脚本模板 1 条（⑨ 走界面删掉；没删成 finally 兜底）+ 用例 1 条（finally 删）。
 *
 * 前置：前端 3066 + 后端 3088 都在跑，库里至少一个项目。
 * 用法：node scripts/ui-verify/_verify_script_library.mjs
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { realToken, seedScript } from "./_auth.mjs";

const WEB = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";
const OUT = new URL("./shots_scriptlib/", import.meta.url).pathname.replace(/^\//, "");

/** 靶子脚本：名字带门禁标记，跑完删掉。改名那步换成 NAME_B。 */
const NAME_A = "库门禁-新建的模板";
const NAME_B = "库门禁-改过名的模板";
/** 脚本正文刻意不带引号/括号：Monaco 的自动补全会把它们改写成别的东西。 */
const CODE = "y = 424242  # 脚本库门禁";
/** ⑥ 的靶子：这串必须在开关脚本库之后还留在接口名称里。 */
const API_NAME = "库门禁-没保存的接口名";
/** ⑧⑨ 的落脚点。 */
const TMP_CASE_NAME = "库门禁临时用例";

const fail = [];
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
  const auth = { Authorization: `Bearer ${token}`, "Content-Type": "application/json" };

  const projects = unwrap(await (await fetch(`${API}/projects`, { headers: auth })).json());
  if (!projects.length) {
    console.log("库里一个项目都没有，先建一个项目再跑本门禁。");
    process.exit(1);
  }
  // 两个页面的项目下拉都默认取 projects[0]，造数必须落在同一个项目下
  const pid = projects[0].id;
  const scriptsUrl = `${API}/design/scripts?project_id=${pid}`;
  const before = unwrap(await (await fetch(scriptsUrl, { headers: auth })).json());
  console.log(`项目 #${pid} ${projects[0].name}    已有脚本模板 ${before.length} 个`);
  if (before.some((s) => s.name === NAME_A || s.name === NAME_B)) {
    console.log("库里已有同名门禁脚本（上一次跑漏了清理），先手工删掉再跑。");
    process.exit(1);
  }

  // ---------- 真机 404 信封原文：⑤ 拿它当造响应的 body ----------
  // 不自己编一个 `{"detail": ...}` 或 `{"message": ...}`：那样验的就只是"我编的形状能渲染"，
  // 而这条断言要证的恰恰是**前端读的键跟后端发的键是同一个**。
  const probe = await fetch(`${API}/design/scripts/2147483600`, { method: "DELETE", headers: auth });
  const probeBody = await probe.text();
  console.log(`真机 404 信封：${probe.status}  ${probeBody.slice(0, 160)}`);
  ok("⑤ 前置：不存在的脚本删起来回 404", probe.status === 404, String(probe.status));
  let probeJson = {};
  try {
    probeJson = JSON.parse(probeBody);
  } catch {
    /* 下面的断言会红 */
  }
  ok("⑤ 前置：信封用的键是 message（不是 detail）", typeof probeJson.message === "string" && !("detail" in probeJson), probeBody.slice(0, 160));
  const BACKEND_WORDS = typeof probeJson.message === "string" ? probeJson.message : "";

  // ---------- 造一条用例（⑧⑨ 的落脚点） ----------
  // 不借用库里已有的用例：⑧ 要在它的前置条件页上开关弹窗，拿别人的用例当靶子，
  // 一次误触就改了人家的脚本。
  let caseId = null;
  const caseCreated = await (
    await fetch(`${API}/design/cases`, {
      method: "POST",
      headers: auth,
      body: JSON.stringify({ project_id: pid, name: TMP_CASE_NAME, case_type: "api" }),
    })
  ).json();
  caseId = caseCreated?.id ?? null;
  if (!caseId) {
    console.log(`造用例失败：${JSON.stringify(caseCreated).slice(0, 200)}`);
    process.exit(1);
  }
  console.log(`造数：用例 #${caseId} ${TMP_CASE_NAME}`);

  const browser = await chromium.launch();
  try {
    // 玻璃档：`[data-material="glass"] [data-surface="overlay"]` 才带 backdrop-filter，
    // 也就是"弹窗套弹窗会被裁"唯一会犯的姿态。solid 档下这一节永远绿。
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await ctx.addInitScript(seedScript({ token, theme: "light", material: "glass" }));
    const page = await ctx.newPage();
    // 删除有 confirm，不接就等于点了取消
    page.on("dialog", (d) => d.accept());

    const panels = page.locator("[data-modal-panel]");
    const apiPanel = panels.filter({ hasText: "接口名称" }).first();
    // 「暂无脚本模板」这句里也有"脚本模板"四个字（就在接口编辑器里），所以只认标题的三种写法
    const libPanel = panels.filter({ hasText: /前置脚本库|新建脚本模板|编辑脚本模板/ }).first();

    // ---------- ① 接口管理 → 新增接口 → 前置条件 → 管理 ----------
    console.log("\n① 接口编辑器「前置条件」里的维护入口");
    await page.goto(`${WEB}/design/apis`, { waitUntil: "domcontentloaded", timeout: 60000 });
    await page.getByRole("button", { name: "新增接口" }).first().click();
    await apiPanel.waitFor({ timeout: 30000 });
    // 先把名字填上：⑥ 要证明开关脚本库不会把它冲掉
    await apiPanel.getByPlaceholder("如：用户登录").fill(API_NAME);
    await apiPanel.getByRole("button", { name: "前置条件" }).click();

    const manage = apiPanel.locator("[data-script-manage]");
    await manage.waitFor({ timeout: 20000 });
    ok("① 「前置条件」页有维护入口", await manage.isVisible());
    ok("① 入口可点（选了项目）", await manage.isEnabled());
    await manage.click();
    await libPanel.waitFor({ timeout: 20000 });
    ok("① 点开就是脚本库", flat(await libPanel.innerText()).includes("前置脚本库"),
       flat(await libPanel.innerText()).slice(0, 160));
    ok("① 两层弹窗同时在（外层没被顶掉）", (await panels.count()) === 2, String(await panels.count()));
    await page.screenshot({ path: `${OUT}lib_nested_glass.png` });

    // ---------- ② portal：内层不是外层的后代，玻璃档下也没被裁窄 ----------
    const geom = await page.evaluate(() => {
      const list = [...document.querySelectorAll("[data-modal-panel]")];
      const outer = list.find((el) => el.innerText.includes("接口名称"));
      const inner = list.find((el) => el !== outer);
      if (!outer || !inner) return null;
      const ob = outer.getBoundingClientRect();
      const ib = inner.getBoundingClientRect();
      return {
        contained: outer.contains(inner),
        parentIsBodyChild: inner.parentElement?.parentElement === document.body,
        ow: Math.round(ob.width),
        iw: Math.round(ib.width),
        ix: Math.round(ib.x),
        blur: getComputedStyle(outer).backdropFilter,
      };
    });
    console.log(`  外层宽 ${geom?.ow}  内层宽 ${geom?.iw}  内层 x=${geom?.ix}  外层 backdrop-filter=${geom?.blur}`);
    ok("② 玻璃档下外层面板确实带 backdrop-filter（这条不成立，②③ 就没在验最坏姿态）",
       !!geom && geom.blur !== "none" && geom.blur !== "", geom?.blur ?? "(拿不到)");
    ok("② 脚本库面板不是接口编辑器面板的后代（portal 生效）", !!geom && geom.contained === false,
       geom ? `contained=${geom.contained}` : "(拿不到)");
    ok("② 它挂在 body 下的遮罩里", !!geom && geom.parentIsBodyChild);
    ok("② 两层面板宽度相等（被裁进外层时内层会窄掉外层的内边距）",
       !!geom && geom.iw === geom.ow, geom ? `${geom.iw} vs ${geom.ow}` : "(拿不到)");

    // ---------- ③ 新增 ----------
    console.log("\n③ 新增脚本模板");
    await libPanel.getByRole("button", { name: "新建脚本" }).click();
    ok("③ 进入新建态", flat(await libPanel.innerText()).includes("新建脚本模板"));
    await libPanel.getByPlaceholder("如：登录前置准备").fill(NAME_A);

    // Monaco 只取脚本库这层里的那个：接口编辑器的前置条件页同时挂着另一个编辑器
    const libLines = libPanel.locator(".monaco-editor .view-lines").first();
    await libLines.waitFor({ timeout: 40000 });
    // .view-lines 出现≠接得住键盘，刚挂上来那几百毫秒会漏字
    await page.waitForTimeout(700);
    let typed = "";
    for (let attempt = 1; attempt <= 3; attempt++) {
      await libLines.click();
      await page.keyboard.press("Control+A");
      await page.keyboard.press("Backspace");
      await page.keyboard.type(CODE, { delay: 25 });
      await page.waitForTimeout(250);
      typed = flat(await libLines.innerText());
      if (typed === flat(CODE)) break;
      console.log(`  （第 ${attempt} 次输入被改写成 ${JSON.stringify(typed)}，重打）`);
    }
    ok("③ 编辑器内容与输入一致", typed === flat(CODE), JSON.stringify(typed));

    async function saveLib() {
      const settled = page.waitForResponse(
        (res) => new URL(res.url()).pathname === "/api/v1/design/scripts" && res.request().method() !== "GET",
        { timeout: 30000 }
      ).catch(() => null);
      await libPanel.getByRole("button", { name: /^保存/ }).click();
      await settled;
      await page.waitForTimeout(700);
    }
    await saveLib();
    let libText = flat(await libPanel.innerText());
    ok("③ 保存后回到列表", libText.includes("前置脚本库"), libText.slice(0, 160));
    ok("③ 列表里出现了新建的这条", libText.includes(NAME_A), libText.slice(0, 240));
    ok("③ 成功时不许冒出错误条", (await page.locator("[data-script-lib-error]").count()) === 0);

    const afterCreate = unwrap(await (await fetch(scriptsUrl, { headers: auth })).json());
    let scriptId = afterCreate.find((s) => s.name === NAME_A)?.id ?? null;
    ok("③ 后端真落库了", scriptId != null, afterCreate.map((s) => s.name).join("、"));
    ok("③ 正文一并存下来了",
       afterCreate.find((s) => s.id === scriptId)?.content === CODE,
       JSON.stringify(afterCreate.find((s) => s.id === scriptId)?.content ?? null));
    await page.screenshot({ path: `${OUT}lib_created.png` });

    // ---------- ④ 编辑 ----------
    console.log("\n④ 编辑（改名）");
    await libPanel
      .locator("div", { hasText: NAME_A })
      .getByRole("button", { name: "编辑" })
      .last()
      .click();
    await page.waitForTimeout(400);
    const nameInput = libPanel.getByPlaceholder("如：登录前置准备");
    ok("④ 进入编辑态且回显原名", (await nameInput.inputValue()) === NAME_A, await nameInput.inputValue());
    // 正文回显要**轮询**着等：Monaco 拿到新 value 之后重排一遍才落进 .view-lines，
    // 固定等 400ms 时有时读到的还是空的（实测偶发一次），那是门禁自己的 race，
    // 不是产品在丢内容——按毫秒数猜的等待就是这么把红报在无关处的。
    let echoed = "";
    for (let i = 0; i < 20; i++) {
      echoed = flat(await libPanel.locator(".monaco-editor .view-lines").first().innerText());
      if (echoed === flat(CODE)) break;
      await page.waitForTimeout(250);
    }
    ok("④ 正文也回显了", echoed === flat(CODE), JSON.stringify(echoed));
    await nameInput.fill(NAME_B);
    await saveLib();
    libText = flat(await libPanel.innerText());
    ok("④ 列表里换成新名字", libText.includes(NAME_B), libText.slice(0, 240));
    ok("④ 旧名字没了（是改而不是又建一条）", !libText.includes(NAME_A), libText.slice(0, 240));
    const afterEdit = unwrap(await (await fetch(scriptsUrl, { headers: auth })).json());
    ok("④ 后端也是改名而不是新增",
       afterEdit.filter((s) => s.name === NAME_B).length === 1 &&
         afterEdit.length === afterCreate.length,
       `${afterCreate.length} → ${afterEdit.length}`);
    await page.screenshot({ path: `${OUT}lib_renamed.png` });

    // ---------- ⑤ 失败会说话 ----------
    console.log("\n⑤ 保存失败：显示后端原话，不是「未知错误」");
    // 谓词与处理函数都存下来：`page.unroute` 认的是**同一个函数引用**，传一个新写的箭头
    // 函数摘不掉，造出来的 404 会留给后面所有断言。
    const scriptsRoute = (url) => url.pathname === "/api/v1/design/scripts";
    const failPost = async (route) => {
      if (route.request().method() !== "POST") return route.fallback();
      // body 是上面 probe 现取的真机信封原文，一个字节都没改
      return route.fulfill({ status: 404, contentType: "application/json", body: probeBody });
    };
    await page.route(scriptsRoute, failPost);
    await libPanel.getByRole("button", { name: "新建脚本" }).click();
    await libPanel.getByPlaceholder("如：登录前置准备").fill("库门禁-不该存在的脚本");
    await saveLib();
    const errBox = page.locator("[data-script-lib-error]");
    ok("⑤ 页面上出现了错误条（不是 alert，也不是一片沉默）", (await errBox.count()) === 1, String(await errBox.count()));
    const errText = (await errBox.count()) ? flat(await errBox.innerText()) : "";
    console.log(`  错误条：${errText}`);
    ok("⑤ 显示的是后端原话", !!BACKEND_WORDS && errText.includes(BACKEND_WORDS), errText);
    ok("⑤ 不许再显示「未知错误」", !errText.includes("未知错误"), errText);
    ok("⑤ 失败后留在编辑态（改了的内容没被丢掉）",
       flat(await libPanel.innerText()).includes("新建脚本模板"),
       flat(await libPanel.innerText()).slice(0, 160));
    await page.screenshot({ path: `${OUT}lib_save_failed.png` });
    await page.unroute(scriptsRoute, failPost);
    await libPanel.getByRole("button", { name: "取消" }).click();
    await page.waitForTimeout(500);
    ok("⑤ 取消后错误条清掉了", (await page.locator("[data-script-lib-error]").count()) === 0);

    // ---------- ⑥ Esc 只关最上面那层 ----------
    console.log("\n⑥ Esc 只关最上面那层");
    await page.keyboard.press("Escape");
    await page.waitForTimeout(500);
    ok("⑥ 脚本库关掉了", (await libPanel.count()) === 0);
    ok("⑥ 接口编辑器还在", (await apiPanel.count()) === 1);
    const keptName = (await apiPanel.count())
      ? await apiPanel.getByPlaceholder("如：用户登录").inputValue()
      : "(弹窗没了)";
    ok("⑥ 没保存的接口名称一个字没丢", keptName === API_NAME, JSON.stringify(keptName));
    await page.screenshot({ path: `${OUT}lib_esc_topmost.png` });

    // ---------- ⑦ 只读那张卡跟着刷新 + 引入 ----------
    console.log("\n⑦ 「脚本列表」跟着刷新，引入真能用");
    const cardRow = apiPanel.locator("div", { hasText: NAME_B }).last();
    await cardRow.waitFor({ timeout: 15000 });
    ok("⑦ 「脚本列表」卡里出现了刚建的这条（同一个 SWR key）",
       flat(await apiPanel.innerText()).includes(NAME_B));
    await cardRow.getByRole("button", { name: "引入" }).click();
    await page.waitForTimeout(600);
    const mainLines = apiPanel.locator(".monaco-editor .view-lines").first();
    const importedText = flat(await mainLines.innerText());
    ok("⑦ 引入后代码进了主编辑器", importedText === flat(CODE), JSON.stringify(importedText));
    await page.screenshot({ path: `${OUT}lib_imported.png` });

    // 正向对照：Esc 本来是关得掉窗的——⑥ 里外层没关不是因为 Esc 整体失效
    await page.keyboard.press("Escape");
    await page.waitForTimeout(500);
    ok("⑥ 对照：再按一次 Esc，接口编辑器真的关得掉", (await panels.count()) === 0,
       String(await panels.count()));

    // ---------- ⑧⑨ 用例详情页也有入口，且删除是真删 ----------
    console.log("\n⑧⑨ 用例详情页的入口 + 删除");
    await page.goto(`${WEB}/design/cases/${caseId}`, { waitUntil: "domcontentloaded", timeout: 60000 });
    await page.getByRole("button", { name: "前置条件" }).click();
    const caseManage = page.locator("[data-script-manage]");
    await caseManage.waitFor({ timeout: 30000 });
    ok("⑧ 用例详情页的「前置条件」也有维护入口", await caseManage.isVisible());
    await caseManage.click();
    await libPanel.waitFor({ timeout: 20000 });
    libText = flat(await libPanel.innerText());
    ok("⑧ 点开就是同一个脚本库", libText.includes("前置脚本库"), libText.slice(0, 160));
    ok("⑧ 库里能看到那条模板", libText.includes(NAME_B), libText.slice(0, 240));
    await page.screenshot({ path: `${OUT}lib_from_case_detail.png` });

    const delSettled = page
      .waitForResponse((res) => /\/design\/scripts\/\d+$/.test(new URL(res.url()).pathname) && res.request().method() === "DELETE", { timeout: 30000 })
      .catch(() => null);
    await libPanel
      .locator("div", { hasText: NAME_B })
      .locator('[aria-label="删除"]')
      .last()
      .click();
    await delSettled;
    await page.waitForTimeout(800);
    libText = flat(await libPanel.innerText());
    ok("⑨ 列表里没了", !libText.includes(NAME_B), libText.slice(0, 240));
    ok("⑨ 删除也没冒错误条", (await page.locator("[data-script-lib-error]").count()) === 0);
    const afterDelete = unwrap(await (await fetch(scriptsUrl, { headers: auth })).json());
    ok("⑨ 后端也查不到了", !afterDelete.some((s) => s.id === scriptId),
       afterDelete.map((s) => s.name).join("、"));
    ok("⑨ 库里条数回到起点（门禁没留下残渣）", afterDelete.length === before.length,
       `${before.length} → ${afterDelete.length}`);
    if (!afterDelete.some((s) => s.id === scriptId)) scriptId = null;
    await page.screenshot({ path: `${OUT}lib_deleted.png` });
    console.log(`  截图目录：${OUT}`);

    // ---------- ⑧ 补：Esc 在用例详情页也只关脚本库 ----------
    // 这一层外面不是弹窗而是页面，所以关掉不会丢东西——但顺手证一下同一条规则在
    // 只有一层弹窗时照样成立（面板计数从 1 到 0）。
    await page.keyboard.press("Escape");
    await page.waitForTimeout(400);
    ok("⑧ Esc 关得掉（只有一层时）", (await panels.count()) === 0, String(await panels.count()));
  } finally {
    await browser.close();
    // 造了两样就得清两样：按"类别"对账会漏（见 gate-must-clean-every-artifact-it-creates）。
    // 脚本模板正常已由 ⑨ 走界面删掉，这里只兜住"⑨ 没跑到/没删成"的情况：按名字重查，
    // 别指望 try 块里那个 scriptId（前面任何一步抛异常都还没赋值就跳到这儿了）。
    const left = unwrap(await (await fetch(`${API}/design/scripts?project_id=${pid}`, { headers: auth })).json());
    for (const s of left.filter((x) => x.name === NAME_A || x.name === NAME_B)) {
      const res = await fetch(`${API}/design/scripts/${s.id}`, { method: "DELETE", headers: auth });
      console.log(`清理：删残留脚本模板 #${s.id}「${s.name}」 -> ${res.status}`);
    }
    if (caseId) {
      const res = await fetch(`${API}/design/cases/${caseId}`, { method: "DELETE", headers: auth });
      console.log(`清理：删用例 #${caseId} -> ${res.status}`);
    }
  }

  console.log("\n" + "=".repeat(60));
  console.log(fail.length ? `${fail.length} 项失败：\n  - ${fail.join("\n  - ")}` : "全部通过");
  process.exit(fail.length ? 1 : 0);
})();
