/**
 * CI 触发页（§5.47）的浏览器取证：地址真能用、开关真落库、失败真说话。
 *
 * 这一页本来的产出只有一样东西——一条能贴进 Jenkins 的 Webhook 调用。而它三处都断着：
 *
 *   ① 「Webhook 地址」列读的是 `webhook_url`，后端列表端点**从来没回过这个字段**，
 *      于是页面上显示的是 `undefined`、点「复制地址」复制到的是 `http://host` + `undefined`；
 *   ② 「已启用 / 已停用」开关发的是 `PUT /ci/triggers/{id}`，后端**没有这条路由**（405）。
 *      `onChange` 里是裸 `await`，rejection 没人接：开关弹回原位、页面上一个字都没有。
 *      而 `enabled` 在 webhook 端点是真读的，所以这等于"停不掉一个已经发出去的地址"；
 *   ③ 「调用方式」那段 curl 印的是 `?token=YOUR_TOKEN`，而端点要的是 `X-CI-Token`
 *      请求头——照抄必得 422（真机验过）。
 *
 * 所以本脚本的每一节都对着其中一条：
 *
 *   ① 地址列是完整 URL（http 开头 + 真实挂载路径），且**不含 `undefined`**
 *   ② 开关：点一下 → 文案与 aria-checked 都翻面 → **刷新后仍然是停用**（证明落库了，
 *      不是本地 state 演的）
 *   ③ 失败要说话：把 PUT 拦成 500 信封，断言页面上出现「停用失败：」+ 后端那句原话。
 *      正向对照在 ② 之后：成功那次 `[data-ci-error]` 必须一个都没有——否则这条断言
 *      恒绿（缺失式断言旁边必须有会红的对照，见 gate-innertext-misses-input-values）
 *   ④ 「调用方式」含 `X-CI-Token`、不含 `?token=`
 *   ⑤ 「复制调用命令」按钮真把可跑的命令写进剪贴板（含该行自己的 token）——
 *      页面上从来不显示 token，这个按钮是唯一的出口，它坏了这一页就没有产出
 *
 * 造数：一条触发器（名字带随机后缀），finally 里按平台端点删掉。
 * 前置：前端 3066 + 后端 3088 都在跑，库里至少有一个项目。
 * 用法：node scripts/ui-verify/_verify_ci_trigger.mjs
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { realToken, seedScript } from "./_auth.mjs";

const WEB = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";
const OUT = new URL("./shots_ci/", import.meta.url).pathname.replace(/^\//, "");

const STAMP = Date.now().toString(36).slice(-5);
const NAME = `【门禁】CI触发器_${STAMP}`;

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

const unwrap = (b) =>
  Array.isArray(b) ? b : b?.items || b?.data?.items || (Array.isArray(b?.data) ? b.data : []);

const flat = (s) => (s || "").replace(/\s+/g, " ").trim();

async function main() {
  mkdirSync(OUT, { recursive: true });
  token = await realToken();

  const projects = unwrap((await call("GET", "/projects")).body);
  const pid = projects?.[0]?.id;
  if (!pid) {
    console.log("  [FAIL] 库里没有项目，无法取证");
    process.exit(1);
  }
  // 页面的项目下拉默认取 projects[0]，所以造数必须落在这个项目上，否则列表里看不见
  const created = await call("POST", "/ci/triggers", {
    project_id: pid,
    name: NAME,
    target_type: "case",
    target_id: 1,
  });
  const tid = created.body?.data?.id;
  const ciToken = created.body?.data?.token;
  ok("造数：触发器已创建", !!tid, `status=${created.status}`);
  if (!tid) process.exit(1);

  const browser = await chromium.launch();
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await context.grantPermissions(["clipboard-read", "clipboard-write"], { origin: WEB });
  await context.addInitScript(seedScript({ token }));
  const page = await context.newPage();

  try {
    await page.goto(`${WEB}/execution/ci`, { waitUntil: "domcontentloaded" });
    const row = page.locator("tbody tr", { hasText: NAME }).first();
    await row.waitFor({ timeout: 40000 });

    // ---------- ① Webhook 地址 ----------
    const urlCell = flat(await row.locator("[data-ci-url]").innerText());
    ok("① 地址列显示完整 URL（http 开头）", /^https?:\/\//.test(urlCell), urlCell);
    ok("① 地址里含真实挂载路径 /api/v1/ci/trigger", urlCell.includes("/api/v1/ci/trigger"), urlCell);
    ok("① 地址里没有 undefined", !urlCell.includes("undefined"), urlCell);

    // ---------- ④ 调用方式 ----------
    const howto = flat(await page.locator("[data-ci-howto]").innerText());
    ok("④ 调用方式用 X-CI-Token 请求头", howto.includes("X-CI-Token"), howto);
    ok("④ 调用方式不再印 ?token=", !howto.includes("?token="), howto);

    // ---------- ② 开关落库 ----------
    const sw = row.locator('[role="switch"]');
    const state = () => row.locator("[data-ci-state]").innerText().then(flat);
    ok("② 初始是已启用", (await state()) === "已启用", await state());
    ok("② aria-checked 与文案一致", (await sw.getAttribute("aria-checked")) === "true");

    const put = page.waitForResponse(
      (r) => r.request().method() === "PUT" && r.url().includes("/ci/triggers/"),
      { timeout: 30000 }
    );
    await sw.click();
    const putRes = await put;
    ok("② PUT 回 200（这条路由以前不存在，是 405）", putRes.status() === 200, `status=${putRes.status()}`);
    await page.waitForFunction(
      () => document.querySelector("[data-ci-state]")?.textContent?.includes("已停用"),
      null,
      { timeout: 20000 }
    );
    ok("② 点完显示已停用", (await state()) === "已停用", await state());
    ok("② aria-checked 跟着翻面", (await sw.getAttribute("aria-checked")) === "false");
    // 正向对照：成功这次页面上不许有错误条——否则 ③ 的断言恒绿
    ok("② 成功时没有错误提示（③ 的对照）", (await page.locator("[data-ci-error]").count()) === 0);
    await page.screenshot({ path: `${OUT}ci_disabled.png`, fullPage: false });

    // 真落库？重开页面再看一次（本地 state 演不出来）
    await page.reload({ waitUntil: "domcontentloaded" });
    const row2 = page.locator("tbody tr", { hasText: NAME }).first();
    await row2.waitFor({ timeout: 40000 });
    ok(
      "② 刷新后仍是已停用（证明写进库了）",
      flat(await row2.locator("[data-ci-state]").innerText()) === "已停用"
    );
    const fromApi = unwrap((await call("GET", `/ci/triggers?project_id=${pid}`)).body).find(
      (r) => r.id === tid
    );
    ok("② 后端读回 enabled=false", fromApi?.enabled === false, JSON.stringify(fromApi?.enabled));

    // ---------- ⑤ 复制调用命令 ----------
    await row2.getByRole("button", { name: "复制调用命令" }).click();
    await page.waitForTimeout(400);
    const clip = await page.evaluate(() => navigator.clipboard.readText());
    ok("⑤ 复制到的是 curl 命令", clip.startsWith("curl -X POST"), JSON.stringify(clip.slice(0, 60)));
    ok("⑤ 命令里带 X-CI-Token 请求头", clip.includes("X-CI-Token:"), JSON.stringify(clip));
    ok("⑤ 命令里带的是这一行自己的 token", !!ciToken && clip.includes(ciToken));
    ok("⑤ 命令里有请求体（缺 body 会 422）", clip.includes("-d '{}'"), JSON.stringify(clip));
    ok("⑤ 命令里没有 undefined", !clip.includes("undefined"), JSON.stringify(clip));

    // ---------- ③ 失败要说话 ----------
    const BACKEND_SAYS = "服务器内部错误（RuntimeError）：这次请求在后端抛了未处理的异常，完整堆栈见 logs/backend.error.log";
    await page.route("**/api/v1/ci/triggers/*", async (route) => {
      if (route.request().method() !== "PUT") return route.fallback();
      await route.fulfill({
        status: 500,
        contentType: "application/json",
        body: JSON.stringify({ code: 500, message: BACKEND_SAYS, data: null }),
      });
    });
    await row2.locator('[role="switch"]').click();
    const errBox = page.locator("[data-ci-error]");
    await errBox.waitFor({ timeout: 20000 });
    const errText = flat(await errBox.innerText());
    ok("③ 失败时页面上出现提示（不再静默）", errText.length > 0, errText);
    ok("③ 提示点名是哪个动作失败了", errText.includes("启用失败"), errText);
    ok("③ 提示里带后端原话（没被兜底文案吃掉）", errText.includes("RuntimeError"), errText);
    ok("③ 提示指到日志文件", errText.includes("logs/backend.error.log"), errText);
    ok(
      "③ 开关没有假装成功（还停在已停用）",
      flat(await row2.locator("[data-ci-state]").innerText()) === "已停用"
    );
    await page.screenshot({ path: `${OUT}ci_error.png`, fullPage: false });
    await page.unroute("**/api/v1/ci/triggers/*");
  } finally {
    await browser.close();
    // 造的东西按"每一样"清：这一页的造数就一条触发器，走平台端点删
    const del = await call("DELETE", `/ci/triggers/${tid}`);
    ok("清理：触发器已删除", del.status === 200, `status=${del.status}`);
  }

  console.log(fail.length ? `\n失败 ${fail.length} 条：\n  - ${fail.join("\n  - ")}` : "\n全部通过");
  process.exit(fail.length ? 1 : 0);
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
