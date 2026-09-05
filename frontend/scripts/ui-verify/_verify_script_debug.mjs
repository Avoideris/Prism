/**
 * 脚本「调试」取证（§5.44 上半 + §5.46）。
 *
 * 报障原话：「新建脚本模板，新增一个调试的功能」。此前脚本模板只能存进库，
 * 想知道它跑不跑得起来，唯一的办法是把它引入用例、跑一次执行、再去执行详情里翻——
 * 一个 print 打错都得走这一整圈。
 *
 * 这里钉的几件事，都是"看起来能用、其实没用"的那几种：
 *
 *   ① 空内容时按钮是禁用的；有内容才点得动（先证明编辑器的改动真的进了 state）
 *   ② Python 跑通 → 判定「成功」，print 输出与 set_var 清单都在面板上，
 *      变量状态显示中文（`new/changed/same` 这三个后端枚举一个字都不许露出来）
 *   ③ 脚本改了但没重跑 → 面板自己声明「这是改动前那一版的结果」
 *      （不清面板是故意的：打错一个字整块诊断就没了更难用，但也不能拿旧结果骗人）
 *   ④ 报错 → 判定「失败」＋后端原话；JS → 判定「成功」且 console.log 收得上来
 *      （§5.46 装了 quickjs，JS 从"整段跳过"变成真的在跑）；「跳过」那块面板改成
 *      拦响应验渲染——判定既不许显示成功也不许显示失败。执行期跳过是静默的，
 *      调试要是也照抄那份沉默，界面上就会显示"成功"而脚本一行都没跑。
 *   ⑤ 只报变量**名**不报值：项目变量里有令牌密码，调试面板顺手回显一份
 *      就成了读密钥的入口。本脚本自己造一条带密值的变量来验，跑完删掉。
 *   ⑥ 不落库：调试完取消，脚本库里不许多出这条（调试残渣填满脚本库）。
 *   ⑦ 矮屏（1280×700，报障人 1080@125% 的真实可视高）下面板最后一行滚得到——
 *      编辑器 320px 再加一块结果面板，弹窗高度立刻顶到天花板。
 *   ⑧ 用例级前置（`/design/cases/{id}` 的「前置条件」页）也有同一个入口（§5.46）：
 *      直接写在用例上的脚本此前一个调试入口都没有，库里那份救不了它。
 *      顺带验切到 JS 后那句沙箱说明跟着变（旧文案「运行时会跳过」已是假话）。
 *
 * 造数：项目变量 1 条 + 用例 1 条（finally 各删）。脚本模板一条都不建——那正是 ⑥ 要证的。
 *
 * 前置：前端 3066 + 后端 3088 都在跑，库里至少一个项目。
 * 用法：node scripts/ui-verify/_verify_script_debug.mjs
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { realToken, seedScript } from "./_auth.mjs";

const WEB = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";
const OUT = new URL("./shots_scriptdebug/", import.meta.url).pathname.replace(/^\//, "");

/** 调试时填的名字：跑完必须在脚本库里找不到它（⑥ 不落库）。 */
const TMP_NAME = "调试门禁临时脚本";
/** ⑧ 用的临时用例：跑完删掉。 */
const TMP_CASE_NAME = "调试门禁临时用例";
/** 密值必须够独特，才能用"整页找不到"来证明它没被回显。 */
const SECRET = "sk-gate-JIMI-777";
const SECRET_NAME = "门禁密钥";

const fail = [];
// detail 只在失败时打：这里的 detail 多半是整块面板文字，通过时也打会把日志刷没。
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
  // 页面的项目下拉默认取 projects[0]，造数必须落在同一个项目下
  const pid = projects[0].id;
  const scriptsUrl = `${API}/design/scripts?project_id=${pid}`;
  const before = unwrap(await (await fetch(scriptsUrl, { headers: auth })).json());
  console.log(`项目 #${pid} ${projects[0].name}    已有脚本模板 ${before.length} 个`);

  // ---------- 造一条带密值的项目变量（⑤ 的靶子） ----------
  let varId = null;
  const created = await (
    await fetch(`${API}/config/variables`, {
      method: "POST",
      headers: auth,
      body: JSON.stringify({ project_id: pid, name: SECRET_NAME, value: SECRET, scope: "global" }),
    })
  ).json();
  varId = created?.id ?? null;
  if (!varId) {
    console.log(`造项目变量失败：${JSON.stringify(created).slice(0, 200)}`);
    process.exit(1);
  }
  console.log(`造数：项目变量 #${varId} ${SECRET_NAME}`);

  // ---------- 造一条用例（⑧ 的落脚点） ----------
  // 不借用库里已有的用例：⑧ 会往它的前置脚本编辑器里打字，虽然全程不点保存，
  // 但拿别人的用例当靶子，一次误触就把人家的脚本改了。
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
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await ctx.addInitScript(seedScript({ token, theme: "light", material: "solid" }));
    const page = await ctx.newPage();
    await page.goto(`${WEB}/design/cases`, { waitUntil: "domcontentloaded", timeout: 60000 });

    await page.getByRole("button", { name: "前置脚本库" }).click();
    const dlg = page.locator('[role="dialog"]').first();
    await dlg.getByRole("button", { name: "新建脚本" }).click();
    ok("进入新建态", flat(await dlg.innerText()).includes("新建脚本模板"));

    const debugBtn = dlg.locator("[data-script-debug]");
    await debugBtn.waitFor({ timeout: 20000 });
    ok("① 空内容时「调试」是禁用的", await debugBtn.isDisabled());

    await dlg.getByPlaceholder("如：登录前置准备").fill(TMP_NAME);

    // Monaco 里输入：先等编辑器挂上来（dynamic + ssr:false，首次要下载 chunk）
    const lines = dlg.locator(".monaco-editor .view-lines").first();
    await lines.waitFor({ timeout: 40000 });
    // .view-lines 出现≠编辑器接得住键盘：刚挂上来那几百毫秒里输入会漏字
    // （实测第一段被打成 `pint('')准备订单')`——少一个 r，还多出一对自动补全的引号）。
    await page.waitForTimeout(600);

    /** 往编辑器里换一段内容。单行——Monaco 的建议浮层会把 Enter 吃成"接受补全"，
     *  而 Esc 会被 Modal 当成关窗；两个都躲开，Python 用 `;` 连句就够了。
     *
     *  重打三次是为了躲上面那个漏字的race，不是为了把断言蒙过去：自动补全把引号/括号
     *  改写成别的东西是**稳定**行为，三次都会得到同一个结果，断言照样红。 */
    async function typeCode(code) {
      let got = "";
      for (let attempt = 1; attempt <= 3; attempt++) {
        await lines.click();
        await page.keyboard.press("Control+A");
        await page.keyboard.press("Backspace");
        await page.keyboard.type(code, { delay: 25 });
        await page.waitForTimeout(250);
        got = flat(await lines.innerText());
        if (got === flat(code)) break;
        console.log(`  （第 ${attempt} 次输入被改写成 ${JSON.stringify(got)}，重打）`);
      }
      // 自动补全的引号/括号会把输入改写成别的东西，那种失败必须报在这里，
      // 而不是变成一句莫名的"调试结果不对"
      ok(`编辑器里的内容与输入一致：${code}`, got === flat(code), `实际 ${JSON.stringify(got)}`);
    }

    const result = dlg.locator("[data-script-debug-result]");
    async function runDebug() {
      // 等这次请求真的回来，别按毫秒数猜：结果面板一直挂在同一个节点上，
      // `waitFor` 立刻就满足。Python 走子进程实测 364 ms，原来那句 300 ms 的等待
      // 正好压在边界上——第二次调试读到的还是上一次的结果，连"旧结果声明消失"
      // 都跟着红，而真正的产品行为一点问题都没有。
      const settled = page.waitForResponse(
        (res) => res.url().includes("/design/scripts/debug"),
        { timeout: 60000 }
      );
      await debugBtn.click();
      await settled;
      await result.waitFor({ timeout: 60000 });
      // 响应到手到 setState 落进 DOM 之间还有一帧
      await page.waitForTimeout(250);
      return {
        verdict: await result.getAttribute("data-verdict"),
        text: flat(await result.innerText()),
      };
    }

    // ---------- ② Python 跑通 ----------
    await typeCode(`print('准备订单'); set_var('订单号', 'A1')`);
    ok("① 有内容后「调试」可点", await debugBtn.isEnabled());

    let r = await runDebug();
    console.log(`  verdict=${r.verdict}  面板：${r.text.slice(0, 200)}`);
    ok("② 判定为成功", r.verdict === "ok", r.verdict ?? "(无)");
    ok("② 面板上写着「成功」", r.text.includes("成功"));
    ok("② print 输出收上来了", r.text.includes("准备订单"), r.text.slice(0, 160));
    ok("② set_var 的变量名在清单里", r.text.includes("订单号"));
    ok("② 变量状态是中文「新增」", r.text.includes("新增"));
    for (const raw of ["new", "changed", "same"]) {
      ok(`② 后端枚举原值 ${raw} 没露出来`, !r.text.includes(raw), r.text.slice(0, 200));
    }
    ok("② 面板声明沙箱与执行同一套", r.text.includes("沙箱与正式执行同一套"));
    await result.scrollIntoViewIfNeeded();
    await page.screenshot({ path: `${OUT}debug_ok.png` });

    // ---------- ⑤ 变量：只报名字，不报值 ----------
    ok("⑤ 可用变量里有刚造的那条（名字）", r.text.includes(SECRET_NAME), r.text.slice(-200));
    ok("⑤ 面板明说不回显值", r.text.includes("不回显值"));
    ok("⑤ 密值没出现在面板里", !r.text.includes(SECRET));
    const pageHtml = await page.content();
    ok("⑤ 密值也没出现在整页 DOM 里（title 属性里也不许有）", !pageHtml.includes(SECRET));

    // ---------- ⑦ 矮屏下面板最后一行够得着 ----------
    // 编辑器 320px + 结果面板 ≈ 200px，弹窗高度立刻顶到天花板。报障人的真实姿态是
    // 1080@125% ≈ 700px 可视高（见 2026-08-21 那次"最后一条显示不全"），
    // 1440×900 下永远绿。这里把姿态压到 700 再验最后一行能不能滚到眼前。
    await page.setViewportSize({ width: 1280, height: 700 });
    await page.waitForTimeout(300);
    const lastLine = result.getByText("不回显值");
    await lastLine.scrollIntoViewIfNeeded();
    await page.waitForTimeout(200);
    const box = await lastLine.boundingBox();
    ok(
      "⑦ 700px 矮屏下面板最后一行能完整滚到可视区",
      !!box && box.y >= 0 && box.y + box.height <= 700,
      box ? `y=${Math.round(box.y)} h=${Math.round(box.height)}` : "拿不到 boundingBox"
    );
    await page.screenshot({ path: `${OUT}debug_ok_700px.png` });
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.waitForTimeout(300);

    // ---------- ③ 改了脚本但没重跑 ----------
    await lines.click();
    await page.keyboard.press("End");
    await page.keyboard.type("  # 改一笔");
    await page.waitForTimeout(300);
    let text = flat(await result.innerText());
    ok("③ 改脚本后面板声明结果是旧的", text.includes("改动前那一版"), text.slice(0, 160));
    ok("③ 结果本身还留着（不是一改就清空）", text.includes("准备订单"));
    await page.screenshot({ path: `${OUT}debug_stale.png` });

    // ---------- ④-1 报错 ----------
    await typeCode(`raise RuntimeError('库里没这条数据')`);
    r = await runDebug();
    console.log(`  verdict=${r.verdict}  面板：${r.text.slice(0, 200)}`);
    ok("④ 判定为失败", r.verdict === "failed", r.verdict ?? "(无)");
    ok("④ 面板上写着「失败」", r.text.includes("失败"));
    ok("④ 后端报错原话在面板上", r.text.includes("库里没这条数据"), r.text.slice(0, 200));
    ok("④ 重跑后旧结果声明消失", !r.text.includes("改动前那一版"));
    ok("④ 一个变量都没赋时明说后续取不到", r.text.includes("没有给任何变量赋值"), r.text.slice(0, 240));
    await page.screenshot({ path: `${OUT}debug_failed.png` });

    // ---------- ④-2 JS 真的在跑（装了 quickjs 之后） ----------
    // 本机装上 quickjs 之前，这一节验的是"JS → 跳过"。现在 JS 判定应当变成成功/失败，
    // 而 console.log 能不能收上来是这次唯一会静默坏掉的地方：裸 QuickJS 上下文里
    // 没有 console，不给就位就会变成 ReferenceError（"跳过"改判成"失败"）。
    const langSel = dlg.locator("select").filter({ hasText: "Python" }).first();
    await langSel.selectOption("javascript");
    await page.waitForTimeout(200);
    await typeCode(`console.log('JS 跑了'); set_var('jsToken', 'J-1')`);
    r = await runDebug();
    console.log(`  verdict=${r.verdict}  面板：${r.text.slice(0, 200)}`);
    ok("④ JS 判定为成功（不再是跳过）", r.verdict === "ok", r.verdict ?? "(无)");
    ok("④ JS 的 console.log 收上来了", r.text.includes("JS 跑了"), r.text.slice(0, 200));
    ok("④ JS 的 set_var 变量名在清单里", r.text.includes("jsToken"), r.text.slice(0, 240));
    ok("④ JS 变量状态也是中文「新增」", r.text.includes("新增"), r.text.slice(0, 240));
    ok("④ 不许再说「未安装 quickjs」", !r.text.includes("quickjs"), r.text.slice(0, 200));
    await page.screenshot({ path: `${OUT}debug_js_ok.png` });

    // ---------- ④-3 跳过的那块面板（造响应） ----------
    // 装了 quickjs 之后，本机再也造不出真的 skipped 响应了（语言下拉只有 Python/JS
    // 两项，未知语言进不来）。但换平台装不上 wheel 的机器上这块面板照样要出现，
    // 所以这一节改成拦响应、只验**面板的渲染**——判定要落在"跳过"上，
    // 既不许显示成功也不许显示失败。后端那半由 test_script_debug.py 的降级用例守着。
    await page.route("**/api/v1/design/scripts/debug", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          ok: false,
          skipped: true,
          error: "未安装 quickjs（pip install quickjs），JS 前置脚本暂不可执行",
          output: "",
          elapsed_ms: 0,
          available: [],
          set_vars: [],
        }),
      })
    );
    r = await runDebug();
    console.log(`  verdict=${r.verdict}  面板：${r.text.slice(0, 200)}`);
    ok("④ 跳过时判定为 skipped", r.verdict === "skipped", r.verdict ?? "(无)");
    ok("④ 面板上写着「跳过」", r.text.includes("跳过"));
    ok("④ 跳过时不说「成功」", !r.text.includes("成功"), r.text.slice(0, 200));
    ok("④ 跳过时也不说「失败」", !r.text.includes("失败"), r.text.slice(0, 200));
    ok("④ 说清为什么跳过（quickjs）", r.text.includes("quickjs"), r.text.slice(0, 200));
    await page.screenshot({ path: `${OUT}debug_skipped.png` });
    await page.unroute("**/api/v1/design/scripts/debug");

    // ---------- ⑥ 不落库 ----------
    await dlg.getByRole("button", { name: "取消" }).click();
    await page.waitForTimeout(600);
    const listText = flat(await dlg.innerText());
    ok("⑥ 调试过的临时脚本没进列表", !listText.includes(TMP_NAME), listText.slice(0, 240));
    const after = unwrap(await (await fetch(scriptsUrl, { headers: auth })).json());
    ok("⑥ 库里脚本条数没变", after.length === before.length, `${before.length} → ${after.length}`);
    ok(
      "⑥ 库里也没有同名脚本",
      !after.some((s) => s.name === TMP_NAME),
      after.map((s) => s.name).join("、")
    );

    // ---------- ⑧ 用例级前置也有这个入口（§5.46） ----------
    // 上面七节全在**脚本模板**那个弹窗里。而直接写在用例上的前置脚本此前一个调试入口
    // 都没有：库里那份调试按钮救不了它。这一节走 /design/cases/{id} 的「前置条件」页，
    // 证的是同一块面板真的接上了——本仓最常犯的偏移就是"组件写了、没人渲染"。
    // 不点保存：调试本身不落库，用例上的 pre_script 也就不该被这支门禁改掉。
    console.log("\n⑧ 用例级前置条件页的调试入口");
    {
      await page.goto(`${WEB}/design/cases/${caseId}`, {
        waitUntil: "domcontentloaded",
        timeout: 60000,
      });
      await page.getByRole("button", { name: "前置条件" }).click();
      const caseDebug = page.locator("[data-precondition-debug]");
      await caseDebug.waitFor({ timeout: 30000 });
      ok("⑧ 空脚本时「调试」是禁用的", await caseDebug.isDisabled());

      const caseLines = page.locator(".monaco-editor .view-lines").first();
      await caseLines.waitFor({ timeout: 40000 });
      await page.waitForTimeout(600);
      let typed = "";
      for (let attempt = 1; attempt <= 3; attempt++) {
        await caseLines.click();
        await page.keyboard.press("Control+A");
        await page.keyboard.press("Backspace");
        await page.keyboard.type(`print('用例级前置'); set_var('caseVar', 'C-1')`, { delay: 25 });
        await page.waitForTimeout(250);
        typed = flat(await caseLines.innerText());
        if (typed === `print('用例级前置'); set_var('caseVar', 'C-1')`) break;
        console.log(`  （第 ${attempt} 次输入被改写成 ${JSON.stringify(typed)}，重打）`);
      }
      ok("⑧ 编辑器里的内容与输入一致", typed === `print('用例级前置'); set_var('caseVar', 'C-1')`,
         JSON.stringify(typed));
      ok("⑧ 有内容后「调试」可点", await caseDebug.isEnabled());

      const caseResult = page.locator("[data-script-debug-result]");
      const settled = page.waitForResponse(
        (res) => res.url().includes("/design/scripts/debug"),
        { timeout: 60000 }
      );
      await caseDebug.click();
      await settled;
      await caseResult.waitFor({ timeout: 60000 });
      await page.waitForTimeout(250);
      const caseText = flat(await caseResult.innerText());
      console.log(`  verdict=${await caseResult.getAttribute("data-verdict")}  面板：${caseText.slice(0, 200)}`);
      ok("⑧ 判定为成功", (await caseResult.getAttribute("data-verdict")) === "ok", caseText.slice(0, 200));
      ok("⑧ print 输出收上来了", caseText.includes("用例级前置"), caseText.slice(0, 200));
      ok("⑧ set_var 变量名在清单里", caseText.includes("caseVar"), caseText.slice(0, 240));
      ok("⑧ 这里也只报名字不报值", caseText.includes("不回显值") && !caseText.includes(SECRET),
         caseText.slice(0, 240));
      await page.screenshot({ path: `${OUT}debug_case_level.png` });

      // 切到 JS：那句沙箱说明要跟着变（Python 那句"子进程隔离"对 JS 是假话）
      const caseLang = page.locator("select").filter({ hasText: "Python" }).first();
      await caseLang.selectOption("javascript");
      await page.waitForTimeout(300);
      const noteText = flat(await page.locator("[data-js-sandbox-note]").innerText());
      ok("⑧ 切 JS 后有沙箱说明，且说的是 QuickJS", noteText.includes("QuickJS"), noteText.slice(0, 200));
      ok("⑧ 那句说明不许再说「运行时会跳过」", !noteText.includes("运行时会跳过"), noteText.slice(0, 200));
      await page.screenshot({ path: `${OUT}debug_case_js_note.png` });
    }
    console.log(`  截图目录：${OUT}`);
  } finally {
    await browser.close();
    // 造了两样就得清两样：按"类别"对账会漏，上一轮 14 条门禁造数就是这么攒在
    // 用户的执行记录页上的（见 gate-must-clean-every-artifact-it-creates）。
    if (varId) {
      const res = await fetch(`${API}/config/variables/${varId}`, { method: "DELETE", headers: auth });
      console.log(`清理：删项目变量 #${varId} -> ${res.status}`);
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
