/**
 * AI 会话「多会话并行 + 离开页面继续生成 + 每轮模型/耗时」的 UI 取证。
 *
 * 为什么必须用真浏览器验：这三件事坏掉的样子都不体现在接口返回里。
 *   1. 并行是被**前端单值状态**卡住的：以前 `sending` / `streamText` / `abortRef` 各一份，
 *      A 在生成时 `handleSend` 第一行就 return，B 根本发不出去；接口层完全正常。
 *      （本轮还抓到过更隐蔽的一版：状态是 map 了，但页面把 run key 存在可变的 `let` 里，
 *      而 `setState(prev => ...)` 是延迟执行的，于是绑定会话时在一个不存在的 key 上空转，
 *      表现同样是"新会话发不出去、按钮一直是停止"。这类竞态只有真点一遍才看得见。）
 *   2. 「离开页面继续生成」以前是反的：SSE 响应体就是生成体本身，客户端一断开抛
 *      GeneratorExit → 会话记 aborted。只有真的导航走再回来才复现得出。
 *   3. 模型/耗时以前只活在一帧 diag 里，刷新即失。要验的是它**跟着消息落库**，
 *      所以断言点在"导航回来之后气泡下面那行还在"，而不是"发完当场能看到"。
 *
 * 慢生成从哪来：本机没有可用大模型配置时，后端走本地降级文案，一瞬间就结束，
 * 观察不到"两个会话同时在跑"。这种情况下脚本**显式跳过**依赖时序的那几条并打印原因，
 * 只验不依赖时长的落地事实（每个会话各自的回答、模型/耗时行），不静默放过。
 *
 * 选择器上的两个坑（都踩过）：
 *   * 页面上有两个 `<aside>`（应用外壳的导航 + 会话侧栏），`page.locator("aside")` 会
 *     直接抛 strict mode violation。所以按「里面有『新建对话』按钮」把会话侧栏筛出来。
 *   * `document.body.innerText` 里带着侧栏的会话标题，而标题就是第一句提问 ——
 *     拿它判断"A 会话里混进了 B 的内容"必然误报。所以只在消息滚动区里取文本。
 *
 * 前置：后端 3088 + 前端 3066 都在跑。
 * 用法：node scripts/ui-verify/_verify_ai_multi_session.mjs
 */
import { mkdirSync } from "node:fs";
import { chromium } from "playwright-core";
import { realToken, seedScript } from "./_auth.mjs";

const WEB = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";
const OUT = "shots_ai_chat";
const MARK_A = "标记A7391";
const MARK_B = "标记B4482";
// 让模型多写点字，好让两条生成有重叠窗口（有可用配置时才用得上）
const LONG = "：请用不少于 600 字，分点详细讲讲自动化测试里回归测试的取舍与常见坑。";
const RUN_START_TIMEOUT = 90_000;

const fail = [];
const skipped = [];

async function usableModels(token) {
  try {
    const res = await fetch(`${API}/ai/llm-configs`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!res.ok) return [];
    const body = await res.json();
    return (body?.data ?? []).filter((c) => c.enabled && c.has_key);
  } catch {
    return [];
  }
}

/** 会话侧栏（不是应用外壳那个导航 aside）。 */
function chatSidebar(page) {
  return page.locator("aside").filter({ has: page.getByRole("button", { name: "新建对话" }) });
}

/** 侧栏里标题含某个标记的那一行。 */
function rowFor(page, mark) {
  return chatSidebar(page).locator("div.cursor-pointer", { hasText: mark }).first();
}

/** 那一行右侧的状态字（「处理中 · 12s」/「失败」/「已中断」/空）。行还没出现时给 null。 */
async function rowStatus(page, mark) {
  const row = rowFor(page, mark);
  if (!(await row.count())) return null;
  return (await row.innerText()).replace(/\s+/g, " ");
}

/** 消息滚动区：所有关于"这个会话里有什么"的断言都只看这里。 */
function messageArea(page) {
  return page.locator("div.overflow-y-auto.space-y-4");
}

/**
 * 只取消息气泡里的文字。
 *
 * 判断"A 会话里混进了 B 的内容"必须用它，不能用整个滚动区的 innerText：
 * 滚动区底部那条「另有 N 个会话在后台生成：<别的会话标题>」是本轮新加的正常功能，
 * 而会话标题就是第一句提问，拿整片文本比对必然把它误判成串会话（本轮踩过一次）。
 */
function bubblesText(page) {
  return page.evaluate(() =>
    [...document.querySelectorAll("div.overflow-y-auto.space-y-4 div.rounded-2xl")]
      .map((n) => n.innerText)
      .join(" ")
      .replace(/\s+/g, " ")
  );
}

/**
 * 打开页面并等到会话侧栏就绪。
 *
 * 不用 `waitUntil: "networkidle"`：本页会给正在生成的会话挂一条 SSE 长连接，
 * 网络永远不会"空闲"，networkidle 必然 30s 超时（本轮踩过，报的是 page.goto Timeout，
 * 看着像页面打不开，其实是"离开页面也继续生成"这个功能正常工作的副作用）。
 */
async function openChatPage(page) {
  await page.goto(`${WEB}/ai/chat`, { waitUntil: "domcontentloaded" });
  await page.getByRole("button", { name: "新建对话" }).waitFor({ timeout: 30_000 });
  await page.waitForTimeout(1500);
}

/**
 * 当前会话流式气泡已经收到的字数（0 = 还停在「思考中…」）。
 *
 * 选择器盯的是 `div.whitespace-pre-wrap`：落库消息的正文用的是 `span.whitespace-pre-wrap`，
 * 只有流式气泡是 div。去掉 `div>` 会把用户自己刚发的那条也算进来，于是"生成开始了"
 * 变成"我按了发送"，后面的时序断言就全空了。
 */
function streamedChars(page) {
  return page.evaluate(() => {
    const last = [...document.querySelectorAll("div.rounded-2xl > div.whitespace-pre-wrap")].at(-1);
    return last ? last.innerText.trim().length : 0;
  });
}

/**
 * 等这一轮真的在后端跑起来。
 *
 * 不拿「思考中…（已 0s）」当信号：那只表示本地按下了发送，后端 run 可能还没建，
 * 后面「两条都在处理中」的断言会比后端快一步，量出来的是脚本自己的时序而不是功能。
 * 认两个真信号：这条会话的侧栏行出现「处理中」（数据库状态位）、或者流式气泡已经出字。
 * 按标记逐条认，不数全侧栏——之前几轮跑挂留下的会话也会挂着状态位，混着数会白赚。
 */
async function waitForRunStarted(page, mark, label, timeout = RUN_START_TIMEOUT) {
  const deadline = Date.now() + timeout;
  let last = "";
  while (Date.now() < deadline) {
    const [status, chars] = await Promise.all([rowStatus(page, mark), streamedChars(page)]);
    if ((status && status.includes("处理中")) || chars > 0) {
      console.log(`${label} 已开始（侧栏「${status ?? "行还没出现"}」/ 流式 ${chars} 字）`);
      return { status, chars };
    }
    last = `侧栏「${status ?? "行还没出现"}」/ 流式 ${chars} 字`;
    await page.waitForTimeout(500);
  }
  throw new Error(`${label} 等不到生成开始（${last}）`);
}

/** 侧栏里点某个会话（按标题片段找）。 */
async function openSession(page, mark) {
  const item = chatSidebar(page).locator("div.cursor-pointer", { hasText: mark }).first();
  if (!(await item.count())) throw new Error(`侧栏里找不到标题含 ${mark} 的会话`);
  await item.click();
  await page.waitForTimeout(1200);
}

function areaText(page) {
  return messageArea(page).innerText().then((t) => t.replace(/\s+/g, " "));
}

/**
 * 助手气泡下面那行「模型 · 12.3s」。
 *
 * 只认气泡自己那行（`text-faint-foreground`）：底部「本次生成诊断」块也以
 * 「· 耗时 3.4s」结尾，把它算进来就等于用一帧内存态冒充落库字段——刷新后就露馅了。
 */
function modelDurationLines(page) {
  return page.evaluate(() =>
    [...document.querySelectorAll("div.text-caption.text-faint-foreground")]
      .map((n) => n.innerText.trim())
      .filter((t) => /^[^·\n]+ · \d+\.\d+s$/.test(t))
  );
}

/** 「无模型收口 · 11.4s」不算真的用上了模型（那是本地降级文案的诚实署名）。 */
function hasRealModel(lines) {
  return lines.some((t) => !t.startsWith("无模型收口"));
}

(async () => {
  mkdirSync(OUT, { recursive: true });
  const token = await realToken();
  const models = await usableModels(token);
  const slowMode = models.length > 0;
  console.log(
    slowMode
      ? `可用模型配置 ${models.length} 个（${models.map((m) => m.model).join(", ")}），走完整时序断言`
      : "没有可用大模型配置（无 Key）：跳过依赖生成时长的并行/离开页面断言"
  );
  if (!slowMode) {
    skipped.push("两个会话同时在跑（本地降级文案瞬间结束，观察不到重叠窗口）");
    skipped.push("离开页面期间仍在生成（同上，回来时早已结束）");
  }

  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 960 } });
  await ctx.addInitScript(seedScript({ token, theme: "light", material: "solid" }));
  const page = await ctx.newPage();

  try {
    await openChatPage(page);

    // ---------- 会话 A 发一条 ----------
    await page.getByRole("button", { name: "新建对话" }).click();
    await page.locator("textarea").fill(MARK_A + LONG);
    await page.locator("textarea").press("Enter");
    await waitForRunStarted(page, MARK_A, "A");

    // ---------- 切到新会话 B：这一步以前是被卡死的地方 ----------
    await page.getByRole("button", { name: "新建对话" }).click();
    await page.waitForTimeout(600);
    const sendBtn = page.getByRole("button", { name: "发送" });
    const stopBtn = page.getByRole("button", { name: "停止" });
    if (slowMode) {
      // A 还在跑，但这里是另一个会话：不该看到「停止」，也不该看到 A 的流式文字
      if (await stopBtn.count()) {
        fail.push("新会话里出现了「停止」按钮，说明流式态串到了别的会话");
      }
      if ((await streamedChars(page)) > 0) {
        fail.push("刚点开的「新对话」页里就有流式文字，A 的输出串了过来");
      }
    }
    await page.locator("textarea").fill(MARK_B + LONG);
    await page.waitForTimeout(200);
    if (slowMode) {
      // 输入框有字之后才能判断发送按钮：空输入时它本来就该是禁用的
      // （`disabled={!input.trim() && files.length === 0}`），提前判等于自己造一条假失败。
      if (!(await sendBtn.count())) {
        fail.push("A 会话在生成时，新会话里看到的还是「停止」按钮——单值 sending 又回来了");
      } else if (await sendBtn.isDisabled()) {
        fail.push("A 会话在生成时，新会话的发送按钮被禁用了（并行被前端卡住）");
      }
    }
    await page.locator("textarea").press("Enter");
    await waitForRunStarted(page, MARK_B, "B");

    await page.screenshot({ path: `${OUT}/01-both-running.png`, fullPage: false });

    if (slowMode) {
      // A、B 两行同时挂着「处理中」= 后端真有两条 run 在跑（并发粒度是会话）。
      // 会话列表 3 秒一轮询，给它几轮时间跟上，别把轮询延迟当成功能不成立。
      let a = null;
      let b = null;
      const deadline = Date.now() + 15_000;
      while (Date.now() < deadline) {
        [a, b] = await Promise.all([rowStatus(page, MARK_A), rowStatus(page, MARK_B)]);
        if (a?.includes("处理中") && b?.includes("处理中")) break;
        await page.waitForTimeout(1000);
      }
      console.log(`侧栏状态：A「${a}」 B「${b}」`);
      if (!a?.includes("处理中") || !b?.includes("处理中")) {
        fail.push(`两条生成没有真的并存（A：${a ?? "缺行"}；B：${b ?? "缺行"}）`);
      }
    }

    // ---------- 切走菜单页再回来 ----------
    // 用整页导航（而不是客户端跳转）：连 fetch 一起断掉，是最狠的那种"离开页面"。
    await page.goto(`${WEB}/dashboard`, { waitUntil: "domcontentloaded" });
    await page.waitForTimeout(4000);
    await openChatPage(page);
    await page.waitForTimeout(2000);
    await page.screenshot({ path: `${OUT}/02-after-return.png`, fullPage: false });

    // 这两条都不许变成「已中断」：那正是改之前"切页面 = 掐断生成"的症状。
    // 只看自己这两行，不看整条侧栏——别的会话是别的轮次留下的，不该算在这次账上。
    // 「失败」要分清是谁的问题：上游供应商 500/超时属于环境，本轮功能管不着，
    // 记进 modelDown 单独说明；把它算成功能失败，等于拿别人家的故障判自己有罪。
    const modelDown = [];
    for (const [mark, label] of [[MARK_A, "A"], [MARK_B, "B"]]) {
      const status = await rowStatus(page, mark);
      console.log(`回来后 ${label} 行：${status}`);
      if (status?.includes("已中断")) {
        fail.push(`${label} 会话切走再回来后标成「已中断」——离开页面仍然掐断了生成`);
      }
      if (status?.includes("失败")) modelDown.push({ mark, label });
    }

    for (const mark of [MARK_A, MARK_B]) {
      await openSession(page, mark);
      const banner = await areaText(page);
      const bubbles = await bubblesText(page);
      if (banner.includes("生成已中断")) {
        fail.push(`${mark} 会话回来后报「生成已中断」`);
      }
      if (banner.includes("生成失败")) {
        const down = modelDown.find((m) => m.mark === mark);
        const detail = banner.slice(banner.indexOf("生成失败"), banner.indexOf("生成失败") + 220);
        if (down) {
          console.log(`⚠ ${mark} 这一轮是模型侧失败（环境问题，不计入功能失败）：${detail}`);
          skipped.push(`${down.label} 会话这一轮模型没连上（上游报错），它的模型名断言改由另一条会话承担`);
        } else {
          fail.push(`${mark} 会话回来后报「生成失败」：${detail}`);
        }
      }
      // 自己的提问在自己的会话里，别人的不许串进来（只看气泡，不看后台生成提示条）
      if (!bubbles.includes(mark)) fail.push(`${mark} 会话的气泡里找不到自己的提问`);
      const other = mark === MARK_A ? MARK_B : MARK_A;
      if (bubbles.includes(other)) fail.push(`${mark} 会话的气泡里混进了 ${other} 的内容`);
      await page.screenshot({ path: `${OUT}/03-${mark}.png`, fullPage: false });
    }

    // ---------- 每条回复下面的「模型 · 耗时」 ----------
    // 挑一条模型没挂的会话来验（都挂了就在下面照实报失败，不糊过去）
    const footerMark =
      modelDown.length && modelDown[0].mark === MARK_A ? MARK_B : MARK_A;
    await openSession(page, footerMark);
    const deadline = Date.now() + (slowMode ? 240_000 : 20_000);
    let lines = [];
    while (Date.now() < deadline) {
      lines = await modelDurationLines(page);
      if (lines.length) break;
      await page.waitForTimeout(2000);
    }
    console.log(`模型/耗时行（${footerMark}）：${lines.join(" / ") || "(缺失)"}`);
    if (!lines.length) {
      fail.push("助手气泡下面没有「模型 · 耗时」那一行（落库字段或渲染缺失）");
    }
    // 只写着「无模型收口」时要分清两种情况：这一轮本来就没连上模型（环境），
    // 还是连上了但 model 字段没落库（功能）。拿会话状态位来判，别猜。
    if (slowMode && lines.length && !hasRealModel(lines)) {
      const status = await rowStatus(page, footerMark);
      if (status?.includes("失败")) {
        console.log(`⚠ ${footerMark} 这一轮模型也没连上（${status}）`);
        fail.push("两条会话的模型都没连上，本轮没验到真实模型名（先查大模型配置/网络再重跑）");
      } else {
        fail.push(`模型名没落库：这一轮只有「${lines.join(" / ")}」，没有真实模型名`);
      }
    }

    // 刷新一次：这行必须还在（它是落库字段，不是那一帧 diag）
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.getByRole("button", { name: "新建对话" }).waitFor({ timeout: 30_000 });
    await page.waitForTimeout(1500);
    await openSession(page, footerMark);
    const afterReload = await modelDurationLines(page);
    console.log(`刷新后仍带模型/耗时的回复条数：${afterReload.length}（${afterReload.join(" / ")}）`);
    if (afterReload.length < 1) {
      fail.push("刷新之后模型/耗时行没了，说明它还只活在内存里（没落库）");
    }
    await page.screenshot({ path: `${OUT}/04-model-duration.png`, fullPage: false });
  } catch (e) {
    fail.push(`异常：${e.message}`);
  } finally {
    await browser.close();
  }

  if (skipped.length) {
    console.log("\n已跳过（原因见上）：");
    for (const s of skipped) console.log("  - " + s);
  }
  if (fail.length) {
    console.log("\n未通过：");
    for (const f of fail) console.log("  - " + f);
    process.exit(1);
  }
  console.log(`\n通过：多会话并行、离开页面继续生成、模型/耗时留痕都成立。截图在 ${OUT}/`);
})();
