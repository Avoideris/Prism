/**
 * 接口夹具（§5.39）的浏览器取证：管理入口 → 列表角标 → 执行提示 → 矮视口姿态。
 *
 * 夹具的产品难点是**它不在任何用例里出现**：装载后对范围内所有用例隐式生效。
 * 因此界面上必须有几处让它现形，这几处就是本脚本的主体：
 *
 *   ① 接口管理页的「夹具」入口与弹窗里的清单（配了什么、在哪看）
 *   ② 接口列表上被夹具引用的那一行挂角标「夹具·会话 / 夹具·用例」
 *      —— 否则"这个接口会被自动执行"在界面上无处可见
 *   ③ 删这个被引用的接口时，弹出的是后端点名夹具的那句话，不是一句"删除失败"
 *   ④ 执行结果里的 notes 行「本次执行装载 N 个接口夹具…」
 *      —— 把"没装载"和"装载了但没生效"分成两种可区分的症状
 *
 * 角标那条是**前后对照**：先断言新建的接口上没有角标，建完夹具再断言出现，
 * 改成用例档再断言文字跟着变、且旧档位角标不再挂着。只断"有角标"的话，项目里
 * 恰好已有别的夹具引用了同一个接口时会假绿。为此接口是本脚本自己造的（名字带
 * 随机后缀），不借库里现成的。
 *
 * ⑤ 矮视口：1080@125% ≈ 700px 可视高。弹窗里有 Monaco，`fill` 不能开（会被压扁），
 * 于是正文靠自身滚动——「最后一条够不着」正是这类弹窗的老毛病。这里不只看保存按钮
 * 在不在 DOM 里，而是**真点一下**并断言后端那句校验原文出现：一次同时证了按钮点得到、
 * 请求发出去了、以及报错没被 `e instanceof Error` 那种写法吞掉。
 *
 * 造的东西全部在 finally 里删掉——夹具是项目级 autouse，留在库里会影响用户之后
 * 每一次执行。**这一条要按"每一样"数**：本门禁跑在用户自己的项目里（页面的项目下拉
 * 默认取 projects[0]，另建临时项目界面上看不见），除了接口和夹具，④ 还会真跑一次
 * 执行——那条执行记录一开始漏在清单外，跑几轮就在「执行记录」页上攒了一排
 * 「门禁 接口夹具装载提示 …」。加东西时同步加到 finally，别只加到 try 里。
 *
 * 前置：前端 3066 + 后端 3088 都在跑，且库里至少有一个项目、该项目下至少有一个用例
 * （④ 要真跑一次执行；本机那条用例叫 `bell-gate-fixture-health`，门禁造数用的，别删）。
 * 用法：node scripts/ui-verify/_verify_api_fixture.mjs
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { realToken, seedScript } from "./_auth.mjs";

const WEB = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";
const OUT = new URL("./shots_fixture/", import.meta.url).pathname.replace(/^\//, "");

const STAMP = Date.now().toString(36).slice(-5);
const API_NAME = `【门禁】夹具专用接口_${STAMP}`;
const FX_NAME = `【门禁】登录夹具_${STAMP}`;

const DLG = '[role="dialog"][aria-label="接口夹具（conftest 式共享前后置）"]';
const REC = '[role="dialog"][aria-label="执行结果"]';

const fail = [];
const ok = (label, cond, detail = "") => {
  console.log((cond ? "  [OK]   " : "  [FAIL] ") + label + (detail ? `  -> ${detail}` : ""));
  if (!cond) fail.push(label);
};

let token = "";

async function call(method, path, body) {
  const res = await fetch(API + path, {
    method,
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let payload = null;
  try {
    payload = await res.json();
  } catch {
    /* 204 之类 */
  }
  return { status: res.status, body: payload };
}

/** 三种信封都兜一下：本仓有的接口回裸数组、有的套 {code,data}、有的再套 items。 */
const unwrap = (b) =>
  Array.isArray(b) ? b : b?.items || b?.data?.items || (Array.isArray(b?.data) ? b.data : []);

/** 接口列表里那一行。按自造的名字定位（带随机后缀，不会撞上库里现成的）。 */
const rowOf = (page, name) => page.locator("tbody tr", { hasText: name }).first();

/** 弹窗里按文字取按钮：`text=保存` 会连「保存中…」一起命中，必须用精确名。 */
const btn = (page, name) => page.locator(DLG).getByRole("button", { name, exact: true });

/** 弹窗里按 aria-label 取下拉。位置序号会随 setup_kind/teardown_kind 的分支变，不能用 nth。 */
const sel = (page, label) => page.locator(`${DLG} select[aria-label="${label}"]`);

const flat = async (locator) => (await locator.innerText()).replace(/\s+/g, " ");

/** 等某一行的角标变成期望文字（SWR 重取有延迟；等不到时下面的断言照样红，不是放宽）。 */
const waitBadge = (page, name, badge) =>
  page
    .waitForFunction(
      ([n, b]) =>
        Array.from(document.querySelectorAll("tbody tr")).some(
          (tr) => tr.innerText.includes(n) && tr.innerText.includes(b)
        ),
      [name, badge],
      { timeout: 15000 }
    )
    .catch(() => {});

/** 保存并等右侧编辑区收起（editing=null → 占位文案出现）。校验失败时会留在编辑态。 */
async function saveAndSettle(page) {
  await btn(page, "保存").click();
  await page
    .waitForSelector(`${DLG} >> text=左侧选一个夹具编辑`, { timeout: 20000 })
    .catch(() => {});
}

(async () => {
  mkdirSync(OUT, { recursive: true });
  token = await realToken();

  const projects = unwrap((await call("GET", "/projects")).body);
  if (!projects.length) {
    console.log("库里一个项目都没有，先建一个项目再跑本门禁。");
    process.exit(1);
  }
  // 页面的项目下拉默认取 projects[0]，这里必须跟它同一个，否则建在别的项目上、界面看不见
  const pid = projects[0].id;
  console.log(`项目 #${pid} ${projects[0].name}    本轮标记 ${STAMP}`);

  const made = await call("POST", "/design/apis", {
    project_id: pid,
    name: API_NAME,
    method: "POST",
    path: `/gate/login/${STAMP}`,
  });
  if (made.status !== 200) {
    console.log(`建接口失败 ${made.status}: ${JSON.stringify(made.body).slice(0, 200)}`);
    process.exit(1);
  }
  const apiId = made.body.id ?? made.body.data?.id;
  console.log(`门禁接口 #${apiId} ${API_NAME}`);

  let fxId = null;
  // ④ 会在**用户自己的项目**里真跑一次执行（页面的项目下拉默认取 projects[0]，
  // 所以不能像 _verify_db_verdict_clamp.mjs 那样另建一个临时项目——建了界面上看不见）。
  // 既然写进了真项目，就必须自己删回去：执行记录会一直挂在「执行记录」页上，
  // 每跑一轮门禁多一条。声明抬到 try 外面，让 finally 够得着。
  let recId = null;
  const browser = await chromium.launch();
  try {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await ctx.addInitScript(seedScript({ token, theme: "light", material: "solid" }));
    const page = await ctx.newPage();

    // ---------- ① 入口 ----------
    console.log("\n== ① 接口管理页的「夹具」入口 ==");
    await page.goto(`${WEB}/design/apis`, { waitUntil: "domcontentloaded", timeout: 60000 });
    await page.waitForSelector("tbody tr", { timeout: 30000 });
    // 列表可能很长，用搜索把自造的那行捞出来（也顺带证了搜索没被这轮改动带坏）
    await page.fill('input[placeholder="搜索接口"]', API_NAME);
    await page.waitForTimeout(1000);
    const row = rowOf(page, API_NAME);
    ok("自造的接口出现在列表里", (await row.count()) === 1, `${await row.count()} 行`);

    const entry = page.getByRole("button", { name: /夹具/ }).first();
    ok("表头有「夹具」按钮", (await entry.count()) > 0);

    // ---------- ② 角标前后对照 ----------
    console.log("\n== ② 角标前后对照 ==");
    ok("建夹具前该行没有夹具角标", !(await flat(row)).includes("夹具·"), await flat(row));

    await entry.click();
    await page.waitForSelector(DLG, { timeout: 20000 });
    await page.screenshot({ path: `${OUT}fixture_modal_empty.png` });

    await btn(page, "新建").click();
    await page.fill(`${DLG} input[placeholder="如：登录取 token"]`, FX_NAME);
    // 会话级本来就是默认值，仍然显式选一次：默认值恰好对会掩掉"绑定没接上"
    await sel(page, "夹具作用域").selectOption("session");
    await sel(page, "前置接口").selectOption(String(apiId));
    ok(
      "前置接口下拉选中了自造的接口",
      (await sel(page, "前置接口").inputValue()) === String(apiId),
      await sel(page, "前置接口").inputValue()
    );
    await page.screenshot({ path: `${OUT}fixture_modal_edit.png` });

    await saveAndSettle(page);
    const dlgText = await flat(page.locator(DLG));
    ok("夹具保存成功（右侧回到占位态、无报错）", dlgText.includes("左侧选一个夹具编辑"), dlgText.slice(0, 260));
    ok("左侧清单里出现这条夹具", dlgText.includes(FX_NAME));
    ok("清单上标出了作用域", dlgText.includes("会话级"), dlgText.slice(0, 200));

    const listed = unwrap((await call("GET", `/design/api-fixtures?project_id=${pid}`)).body);
    const mine = listed.find((f) => f.name === FX_NAME);
    ok("后端真落库了（不是只在前端 state 里）", !!mine, `库里 ${listed.length} 条`);
    if (!mine) throw new Error("夹具没落库，后面的断言没有意义");
    fxId = mine.id;
    ok("落库的 setup_api_id 指向自造接口", mine.setup_api_id === apiId, String(mine.setup_api_id));
    ok("落库的 scope 是 session", mine.scope === "session", String(mine.scope));

    await page.click(`${DLG} [aria-label="关闭"]`);
    await page.waitForSelector(DLG, { state: "detached", timeout: 10000 }).catch(() => {});

    await waitBadge(page, API_NAME, "夹具·会话");
    ok("建完夹具后该行出现角标「夹具·会话」", (await flat(row)).includes("夹具·会话"), await flat(row));
    await page.screenshot({ path: `${OUT}api_row_badge_session.png` });

    // ---------- ③ 改成用例档 → 角标跟着变 ----------
    console.log("\n== ③ 改作用域，角标跟着换 ==");
    await entry.click();
    await page.waitForSelector(DLG, { timeout: 20000 });
    await page.click(`${DLG} >> text=${FX_NAME}`);
    await sel(page, "夹具作用域").selectOption("case");
    ok(
      "切档后说明文案换成用例档的那段（人判断选对没的唯一依据）",
      (await flat(page.locator(DLG))).includes("每条用例（参数化后是每一行）"),
      (await flat(page.locator(DLG))).slice(0, 200)
    );
    await saveAndSettle(page);
    await page.click(`${DLG} [aria-label="关闭"]`);
    await page.waitForSelector(DLG, { state: "detached", timeout: 10000 }).catch(() => {});
    await waitBadge(page, API_NAME, "夹具·用例");
    const rowText = await flat(row);
    ok("角标换成「夹具·用例」", rowText.includes("夹具·用例"), rowText);
    ok("不再显示会话档角标（不是两个都挂着）", !rowText.includes("夹具·会话"), rowText);

    // ---------- ③b 引用守卫在界面上有回执 ----------
    console.log("\n== ③b 删被引用的接口时弹的是后端那句话 ==");
    // 会连着弹两个：confirm(删除接口「…」？) 然后 alert(后端的 409 原文)。
    // 用 page.once 只接得住第一个，第二个会被 Playwright 自动关掉、文案永远看不到。
    const dialogs = [];
    const onDialog = async (d) => {
      dialogs.push(d.message());
      await d.accept();
    };
    page.on("dialog", onDialog);
    await row.locator('button[aria-label="删除"]').click();
    await page.waitForTimeout(2500);
    page.off("dialog", onDialog);
    console.log(`  弹窗 ${dialogs.length} 个：${JSON.stringify(dialogs)}`);
    ok("确认框之后还弹了第二个（拒绝理由）", dialogs.length === 2, `${dialogs.length} 个`);
    ok(
      "拒绝理由点名了是哪个夹具在引用（而不是笼统一句删除失败）",
      dialogs.some((m) => m.includes(FX_NAME)),
      JSON.stringify(dialogs[1] ?? "")
    );
    ok("接口没被删掉", (await row.count()) === 1);

    // ---------- ④ 执行结果里的装载提示 ----------
    console.log("\n== ④ 执行结果 notes 写出装载了几个夹具 ==");
    const cases = unwrap((await call("GET", `/design/cases?project_id=${pid}&page_size=1`)).body);
    if (!cases.length) {
      console.log("  [FAIL] 该项目下没有用例，装载提示测不了（先建一个用例）");
      fail.push("④ 项目下无用例，装载提示未取证");
    } else {
      const run = await call("POST", "/execution/run", {
        project_id: pid,
        case_ids: [cases[0].id],
        name: `门禁 接口夹具装载提示 ${STAMP}`,
      });
      const data = run.body?.data ?? run.body ?? {};
      const notes = data.notes || [];
      // 字段是 record_id 不是 id（run_execution 的返回体）。早先写成 data.id 时这里
      // 恒为 undefined，下面三条断言被整段跳过、门禁照样报"全部通过"——所以取不到就红。
      // 赋给外层的 recId（别写 `const`：那会遮住外层那个，finally 里就删不掉了）
      recId = data.record_id;
      console.log(`  执行 #${recId ?? "?"}：${JSON.stringify(notes)}`);
      ok(
        "接口回的 notes 里有装载行",
        notes.some((n) => String(n).includes("装载") && String(n).includes("夹具")),
        JSON.stringify(notes)
      );
      ok("拿到了执行记录 id（拿不到就没法验弹窗）", !!recId, `record_id=${recId}`);
      if (recId) {
        await page.goto(`${WEB}/execution/records?record=${recId}`, {
          waitUntil: "domcontentloaded",
          timeout: 60000,
        });
        const dlg = await page.waitForSelector(REC, { timeout: 25000 }).catch(() => null);
        ok("执行结果弹窗自动展开", !!dlg);
        if (dlg) {
          const text = await flat(page.locator(REC));
          ok("弹窗里看得到装载提示", text.includes("装载") && text.includes("夹具"), text.slice(0, 300));
          ok("提示里点名了是哪个夹具", text.includes(FX_NAME), text.slice(0, 300));
          await page.screenshot({ path: `${OUT}record_notes_fixture.png` });
        }
      }
    }

    // ---------- ⑤ 700px 可视高 ----------
    console.log("\n== ⑤ 1080@125% ≈ 700px 可视高 ==");
    const short = await browser.newContext({ viewport: { width: 1536, height: 700 } });
    await short.addInitScript(seedScript({ token, theme: "light", material: "solid" }));
    const sp = await short.newPage();
    await sp.goto(`${WEB}/design/apis`, { waitUntil: "domcontentloaded", timeout: 60000 });
    await sp.waitForSelector("tbody tr", { timeout: 30000 });
    await sp.getByRole("button", { name: /夹具/ }).first().click();
    await sp.waitForSelector(DLG, { timeout: 20000 });
    await sp.click(`${DLG} >> text=${FX_NAME}`);
    // 收尾选「清理 SQL」把正文撑到最高：多一个下拉 + 一个 Monaco + 一段说明
    await sel(sp, "收尾类型").selectOption("sql");
    await sp.waitForTimeout(600);

    const geo = await sp.evaluate((s) => {
      const r = document.querySelector(s).getBoundingClientRect();
      return { top: r.top, bottom: r.bottom, vh: window.innerHeight };
    }, DLG);
    ok("弹窗没超出视口上沿", geo.top >= -0.5, `top=${geo.top.toFixed(1)}`);
    ok("弹窗没超出视口下沿", geo.bottom <= geo.vh + 0.5, `bottom=${geo.bottom.toFixed(1)} vh=${geo.vh}`);

    const save = btn(sp, "保存");
    await save.scrollIntoViewIfNeeded();
    await sp.waitForTimeout(300);
    const box = await save.boundingBox();
    ok(
      "保存按钮滚得到、且完整落在视口内",
      !!box && box.y >= 0 && box.y + box.height <= 700.5,
      box ? `y=${box.y.toFixed(1)} h=${box.height.toFixed(1)}` : "取不到"
    );
    await sp.screenshot({ path: `${OUT}fixture_modal_700px.png` });

    // 真点一下。此刻 teardown_kind=sql 但 SQL 是空的，后端必然拒——
    // 断言那句**原文**出现：一次同时证了按钮点得到、请求发出去了、报错没被吞。
    await save.click({ timeout: 5000 });
    await sp.waitForTimeout(1800);
    const afterClick = await flat(sp.locator(DLG));
    ok(
      "点击真的生效，且后端校验原文原样显示",
      afterClick.includes("teardown 选「清理 SQL」时 SQL 不能为空"),
      afterClick.slice(0, 260)
    );
    await sp.screenshot({ path: `${OUT}fixture_modal_700px_error.png` });
    console.log(`  截图目录：${OUT}`);
  } finally {
    // 夹具是项目级 autouse：留在库里会影响用户之后每一次执行，必须删
    if (fxId) {
      const r = await call("DELETE", `/design/api-fixtures/${fxId}`);
      console.log(`\n清理夹具 #${fxId}: HTTP ${r.status}`);
    }
    if (apiId) {
      const r = await call("DELETE", `/design/apis/${apiId}`);
      console.log(`清理接口 #${apiId}: HTTP ${r.status}`);
      ok("删掉夹具后接口能删了（守卫没把功能锁死）", r.status === 200, `HTTP ${r.status}`);
    }
    // ④ 那次真执行留下的记录：不删就一条条堆在用户项目的「执行记录」页上。
    // 通知那条删不掉（收件箱只有 list / read / read-all，刻意没有 delete），不过它按
    // RETENTION_PER_USER=10 滚动淘汰，会被后来的真通知挤掉——记录才是会无限攒的那半。
    if (recId) {
      const r = await call("DELETE", `/execution/records/${recId}`);
      console.log(`清理执行记录 #${recId}: HTTP ${r.status}`);
      ok("门禁自己造的执行记录删干净了", r.status === 200, `HTTP ${r.status}`);
    }
    await browser.close();
  }

  console.log("\n" + "=".repeat(60));
  console.log(fail.length ? `${fail.length} 项失败：\n  - ${fail.join("\n  - ")}` : "全部通过");
  process.exit(fail.length ? 1 : 0);
})();
