/**
 * 登录失败时那句提示要**指得到层**（报障：「怎么现在 admin/admin123 登录不行」）。
 *
 * 报障当天后端进程在 22:02 静默退出（`logs/backend.log` 停在 22:01:59，没有 "Shutting down"、
 * 没有 traceback），前端 3066 还活着。于是点登录只弹一句「登录失败」——报障人自然去怀疑
 * 账号密码，而真因（后端没起）一个字都没出现。
 *
 * ## 为什么"后端没起"不是网络错误
 * 真机量过（起一个 `NEXT_PUBLIC_API_URL=http://127.0.0.1:9` 的第二个 dev 实例）：
 * Next 的 rewrite 代理把上游 ECONNREFUSED 变成 **`500 + 纯文本 "Internal Server Error"`**。
 * 所以 `error.response` 是有的、`error.response.data` 是个**字符串**，
 * 旧代码 `err instanceof Error ? err.message : "登录失败"` 判 false → 只剩兜底那句。
 *
 * ## 为什么必须探一次而不能看状态码
 * 后端**起着**、只是这次请求内部炸了，曾经形状完全一样（那时仓里没注册通用 Exception
 * 处理器，Starlette 默认也回纯文本 500）。① 和 ② 这两节就是同一个状态码、同一个响应体，
 * 只有存活探测的结果不同 —— 两节都在，才证明那句话是探出来的、不是从 500 猜出来的。
 *
 * §5.46 起后端补了兜底处理器（`backend/tests/test_error_envelope.py`），请求内部炸了
 * 会回 `{code, message}` 信封，前端直接显示后端那句话、不再经过探测（⑥ 锁这条）。
 * 但纯文本 500 仍有来路：响应已经开始发之后才炸、或异常发生在兜底处理器管不到的层
 * （ASGI 中间件外侧、uvicorn 自身）。那时与"代理连不上后端"依然同形，所以 ①② 还得都在。
 *
 * ## 节次
 *   ① 后端没起：登录 500 纯文本 ＋ 探测也 500  → 说「后端服务连不上」并报 3088
 *   ② 后端活着但这次炸了：登录 500 纯文本 ＋ 探测 401 → 说「后端内部错误」并指日志
 *   ③ 密码真的错：401 平台结构 → 显示后端那句「用户名或密码错误」，且**页面不许刷新**
 *      （旧代码在 /login 上也执行 `location.href="/login"`，整页刷新会把刚显示的提示
 *        连同表单一起冲掉，于是打错密码的人什么都看不到）
 *   ④ 连不上前端自己：abort → 说「连不上服务」并报 3066
 *   ⑤ 正向对照：不拦截，admin/admin123 真的能进 /dashboard
 *   ⑥ 后端炸了但回了信封（§5.46 之后的真实形状）：显示后端原话，且**不再去探测**
 *   ⑦ 30 秒客户端超时：路由挂着永不响应 → 说「请求超时」并报出秒数
 *
 * ⑦ 会真的等满 30 秒（这条分支就是靠时间触发的，没有别的按法：`api.timeout` 是模块内的
 * 常量，页面里改不到）。所以整支门禁比从前慢约半分钟——慢，但那条分支从此有人看着。
 *
 * ## 这支门禁真的会红
 * 修复前的两处行为各回滚了一次实测：①② 红在 `-> 登录失败`（就是报障看到的那句），
 * ③ 直接连 `#landing-username` 都找不到——401 拦截器整页刷新后登录盒子也关了。
 *
 * 先起 `npm run dev`（3066）与后端（3088，仅 ⑤ 需要），再
 * `node scripts/ui-verify/_verify_login_diag.mjs`。
 */
import { chromium } from "playwright-core";
import { seedScript } from "./_auth.mjs";

const PAGE = "http://localhost:3066/login";
const LOGIN_API = "**/api/v1/auth/login";
const PROBE_API = "**/api/v1/auth/me";

const fail = [];
// detail 只在失败时打：通过时也打会把日志刷没。
const ok = (label, cond, detail = "") => {
  console.log((cond ? "  [OK]   " : "  [FAIL] ") + label + (!cond && detail ? `  -> ${detail}` : ""));
  if (!cond) fail.push(label);
};
const flat = (s) => (s ?? "").replace(/\s+/g, " ").trim();

/** 代理连不上上游时 Next 真正回的东西（真机量的，别改成 JSON）。 */
const proxyDead = (route) =>
  route.fulfill({ status: 500, contentType: "text/plain; charset=utf-8", body: "Internal Server Error" });

async function openLoginBox(browser) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, reducedMotion: "reduce" });
  // 必须匿名：localStorage 里有 token，/login 会自己 replace 到 /dashboard
  await ctx.addInitScript(seedScript({ anonymous: true, theme: "light", material: "solid" }));
  const page = await ctx.newPage();
  await page.goto(PAGE, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForSelector("[data-landing-cta]", { timeout: 60000 });
  await page.click("[data-landing-cta]");
  await page.waitForSelector("#landing-username", { timeout: 15000 });
  return { ctx, page };
}

/** 填表 → 提交 → 把提示语取回来。
 *  提交前在 window 上按一个记号：整页刷新会把它清掉，于是"有没有刷新"是可判的。
 *
 *  记号与输入框都读得很小心：修复前的代码在 /login 上也执行 `location.href="/login"`，
 *  整页刷新后连登录盒子都关了（`boxOpen` 回 false），`#landing-username` 根本不存在。
 *  不兜住就会抛 TimeoutError 崩掉整支脚本——回归时要的是一条红断言，不是一段堆栈。 */
async function submit(page, { username = "admin", password = "admin123", waitMs = 20000 } = {}) {
  await page.fill("#landing-username", username);
  await page.fill("#landing-password", password);
  await page.evaluate(() => {
    window.__loginGateMark = "kept";
  });
  await page.click('button[type="submit"]');
  // waitMs 要盖住那次请求自己的失败时机：⑦ 靠 axios 的 30 秒超时触发，
  // 用默认的 20 秒等就会在提示语出现**之前**放弃，读到空串——一条恒红的假失败。
  await page.waitForSelector("[data-landing-error]", { timeout: waitMs }).catch(() => {});
  await page.waitForTimeout(300);
  const el = page.locator("[data-landing-error]");
  const box = page.locator("#landing-username");
  return {
    message: (await el.count()) ? flat(await el.innerText()) : "",
    markKept: (await page.evaluate(() => window.__loginGateMark).catch(() => null)) === "kept",
    url: page.url(),
    // 输入框的 value 不在 innerText 里，必须单独读——刷新过就会被清空（连框都没了）
    typedUser: (await box.count()) ? await box.inputValue() : "<登录盒子已不在页面上>",
  };
}

const browser = await chromium.launch();
try {
  // ── ① 后端没起：登录与存活探测都撞在代理的 500 上 ───────────────────────────
  console.log("\n① 后端没起（代理 500 纯文本，探测也 500）");
  {
    const { ctx, page } = await openLoginBox(browser);
    await page.route(LOGIN_API, proxyDead);
    await page.route(PROBE_API, proxyDead);
    const r = await submit(page);
    ok("① 提示语点名「后端服务连不上」", r.message.includes("后端服务连不上"), r.message);
    ok("① 提示语给出端口 3088", r.message.includes("3088"), r.message);
    ok("① 提示语明说与账号密码无关", r.message.includes("与账号密码无关"), r.message);
    ok("① 不再是兜底的「登录失败」", r.message !== "登录失败", r.message);
    ok("① 也不是英文原文 Internal Server Error",
       !r.message.includes("Internal Server Error"), r.message);
    await ctx.close();
  }

  // ── ② 后端活着、这次请求炸了：同一个 500 同一个响应体，只有探测不同 ─────────
  console.log("\n② 后端活着但这次请求炸了（探测回 401）");
  {
    const { ctx, page } = await openLoginBox(browser);
    await page.route(LOGIN_API, proxyDead);
    await page.route(PROBE_API, (route) =>
      route.fulfill({
        status: 401,
        contentType: "application/json",
        body: JSON.stringify({ code: 401, message: "无效或过期的令牌", data: null }),
      })
    );
    const r = await submit(page);
    ok("② 提示语点名「后端内部错误」", r.message.includes("后端内部错误"), r.message);
    ok("② 提示语指向 backend.error.log", r.message.includes("backend.error.log"), r.message);
    ok("② 不许说成「连不上」（与①同形，只有探测结果不同）",
       !r.message.includes("连不上"), r.message);
    await ctx.close();
  }

  // ── ③ 密码真的错：后端那句话要到得了眼前，且页面不许刷新 ────────────────────
  console.log("\n③ 密码真的错（401 平台结构）");
  {
    const { ctx, page } = await openLoginBox(browser);
    await page.route(LOGIN_API, (route) =>
      route.fulfill({
        status: 401,
        contentType: "application/json",
        body: JSON.stringify({ code: 401, message: "用户名或密码错误", data: null }),
      })
    );
    const r = await submit(page, { password: "wrong-on-purpose" });
    ok("③ 显示后端原话「用户名或密码错误」", r.message.includes("用户名或密码错误"), r.message);
    ok("③ 不是兜底的「登录失败」", r.message !== "登录失败", r.message);
    ok("③ 页面没有被 401 拦截器刷掉（window 记号还在）", r.markKept, "记号丢了＝整页刷新过");
    ok("③ 输入框里的用户名还在（刷新会清空）", r.typedUser === "admin", JSON.stringify(r.typedUser));
    ok("③ 仍停在 /login", new URL(r.url).pathname === "/login", r.url);
    await ctx.close();
  }

  // ── ④ 连前端自己都连不上 ────────────────────────────────────────────────────
  console.log("\n④ 请求直接失败（abort）");
  {
    const { ctx, page } = await openLoginBox(browser);
    await page.route(LOGIN_API, (route) => route.abort("connectionrefused"));
    const r = await submit(page);
    ok("④ 提示语点名「连不上服务」", r.message.includes("连不上服务"), r.message);
    ok("④ 提示语给出端口 3066", r.message.includes("3066"), r.message);
    await ctx.close();
  }

  // ── ⑤ 正向对照：不拦截，真账号真的能进去 ───────────────────────────────────
  //     没有这一节，上面四节全是"哪儿都找不到"式的断言——把登录整个做坏也一样绿。
  console.log("\n⑤ 正向对照：admin/admin123 真能登进去（需要后端在 3088）");
  {
    const { ctx, page } = await openLoginBox(browser);
    await page.fill("#landing-username", "admin");
    await page.fill("#landing-password", "admin123");
    await page.click('button[type="submit"]');
    const landed = await page
      .waitForURL((u) => new URL(u).pathname.startsWith("/dashboard"), { timeout: 30000 })
      .then(() => true)
      .catch(() => false);
    const err = page.locator("[data-landing-error]");
    ok("⑤ 登录成功并跳到 /dashboard", landed, `停在 ${page.url()}`);
    ok("⑤ 过程中没有弹任何错误提示", (await err.count()) === 0,
       (await err.count()) ? flat(await err.innerText()) : "");
    await ctx.close();
  }

  // ── ⑥ 后端炸了、但回了平台信封（§5.46 之后请求内部炸了的真实形状） ──────────
  //     探测刻意配成"会给出错答案"的那一种：如果哪天 `!envelopeLike(...)` 这个条件被
  //     去掉，这一节就会显示成①那句「后端服务连不上」——即"后端明明起着却说连不上"。
  console.log("\n⑥ 后端回了 500 信封（后端自己那句话要照原样显示，且不许再去探测）");
  {
    const { ctx, page } = await openLoginBox(browser);
    const backendSays =
      "服务器内部错误（RuntimeError）：这次请求在后端抛了未处理的异常，完整堆栈见 logs/backend.error.log";
    await page.route(LOGIN_API, (route) =>
      route.fulfill({
        status: 500,
        contentType: "application/json",
        body: JSON.stringify({ code: 500, message: backendSays, data: null }),
      })
    );
    let probed = false;
    await page.route(PROBE_API, (route) => {
      probed = true;
      return proxyDead(route);
    });
    const r = await submit(page);
    ok("⑥ 显示后端那句话（带异常类名）", r.message.includes("RuntimeError"), r.message);
    ok("⑥ 提示语指向 backend.error.log", r.message.includes("backend.error.log"), r.message);
    ok("⑥ 没有去探存活（响应体已经是平台结构，没有可猜的层）", !probed,
       "探测被调用了：说明 envelopeLike 这道判断失效了");
    ok("⑥ 不许说成「连不上」", !r.message.includes("连不上"), r.message);
    ok("⑥ 不是兜底的「登录失败」", r.message !== "登录失败", r.message);
    await ctx.close();
  }

  // ── ⑦ 客户端 30 秒超时：路由挂着不响应，等 axios 自己放弃 ───────────────────
  //     这一节真的会等满 30 秒。秒数要出现在提示语里：压测那类长操作会单独放宽超时，
  //     写死"30 秒"的文案在那些请求上就是假话（api.ts 从 error.config.timeout 读）。
  console.log("\n⑦ 请求挂住不响应（真等满 30 秒的客户端超时）");
  {
    const { ctx, page } = await openLoginBox(browser);
    // 既不 fulfill 也不 continue：请求就这么悬着，与"后端接了连接但不回话"同形
    await page.route(LOGIN_API, () => {});
    const started = Date.now();
    const r = await submit(page, { waitMs: 45000 });
    const elapsed = Math.round((Date.now() - started) / 1000);
    console.log(`  （实测 ${elapsed} 秒后出现提示）`);
    ok("⑦ 提示语点名「请求超时」", r.message.includes("请求超时"), r.message);
    ok("⑦ 提示语报出秒数 30", r.message.includes("30 秒"), r.message);
    ok("⑦ 不许说成「连不上服务」（那是 abort 那条分支，见④）",
       !r.message.includes("连不上服务"), r.message);
    ok("⑦ 不是兜底的「登录失败」", r.message !== "登录失败", r.message);
    // 时间锚：真是等到客户端超时才报的，不是被别的短路提前弹出来的
    ok("⑦ 确实等到了客户端超时（≥25 秒）", elapsed >= 25, `只等了 ${elapsed} 秒`);
    await ctx.close();
  }
} finally {
  await browser.close();
}

console.log(`\n${fail.length ? `FAILED ${fail.length}` : "ALL PASS"}`);
if (fail.length) fail.forEach((f) => console.log(`  - ${f}`));
process.exit(fail.length ? 1 : 0);
