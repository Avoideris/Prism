/**
 * 技能流式输出的 UI 取证：AI 对话里引用技能、发基金代码，助手气泡必须**边跑边长**，
 * 而不是转圈到最后一次性刷屏。
 *
 * 为什么非要用真浏览器验：这条链路上有三层能把流"攒批"，任一层坏了 HTTP 单测都看不出来。
 *   1. 后端 `subprocess.run` 等进程退出才交出 stdout（backend/tests/test_skill_runtime_stream.py 钉）；
 *   2. 子进程 stdout 是管道时 Python 默认块缓冲（同上）；
 *   3. Next 服务端 gzip：`/api/v1/*` 反代的响应也压，zlib 攒到流结束才吐
 *      —— 后端直连 20+ 个到达时刻、经 3066 只剩 1 个。靠 SSE_HEADERS 的
 *      `no-transform` 挡住（backend/tests/test_sse_headers.py 钉）。
 * 所以这里断言的是**气泡文本长度的增长曲线**：至少要有若干次可见增长，且首次出字
 * 远早于结束。只断言"最后有内容"的话，上面三种坏实现全都能过。
 *
 * 前置：后端 3088 + 前端 3066 都在跑，且已安装 fund-manager-alpha 技能。
 * 用法：node _verify_skill_stream.mjs
 */
import { chromium } from "playwright-core";
import { realToken, seedScript } from "./_auth.mjs";

const WEB = "http://localhost:3066";
const SKILL = "fund-manager-alpha";
const FUND = "163417";
const SAMPLE_MS = 150;
const MAX_WAIT_MS = 180_000;

(async () => {
  const token = await realToken();
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 960 } });
  await ctx.addInitScript(seedScript({ token, theme: "light", material: "solid" }));
  const page = await ctx.newPage();
  const fail = [];

  try {
    await page.goto(`${WEB}/ai/chat`, { waitUntil: "networkidle" });

    // 引用技能：工具条上的「技能」下拉里勾选
    await page.getByRole("button", { name: /技能/ }).click();
    const item = page.locator("label", { hasText: SKILL }).first();
    if (!(await item.count())) throw new Error(`技能下拉里没有 ${SKILL}，先在 Skills 页安装`);
    await item.locator('input[type="checkbox"]').check();
    await page.keyboard.press("Escape");
    await page.locator("textarea").click();

    const input = page.locator("textarea");
    await input.fill(FUND);

    // 采样点：发送中气泡（.whitespace-pre-wrap）里的文本长度
    const t0 = Date.now();
    await input.press("Enter");

    const samples = [];
    let firstTextMs = null;
    let doneMs = null;
    while (Date.now() - t0 < MAX_WAIT_MS) {
      const state = await page.evaluate(() => {
        // 只看最后一个气泡：会话历史里还有上一轮的长回复，取全局最长会一上来就是满值。
        const bubbles = [...document.querySelectorAll(".whitespace-pre-wrap")];
        const last = bubbles[bubbles.length - 1];
        const sending = document.body.innerText.includes("思考中") ||
          /已 \d+s/.test(document.body.innerText);
        return { len: last ? last.innerText.trim().length : 0, sending };
      });
      const ms = Date.now() - t0;
      // 流结束那一刻"发送中"气泡被落库消息替换，最后一个节点会变成用户自己发的
      // 那几个字——气泡变短就是换过了，到此收样。
      if (!state.sending && samples.length) { doneMs = ms; break; }
      if (samples.length && state.len < samples.at(-1).len) { doneMs = ms; break; }
      if (state.len > 0 && firstTextMs === null) firstTextMs = ms;
      if (samples.at(-1)?.len !== state.len) samples.push({ ms, len: state.len });
      await page.waitForTimeout(SAMPLE_MS);
    }

    const growths = samples.filter((s, i) => i > 0 && s.len > samples[i - 1].len).length;
    const finalLen = Math.max(0, ...samples.map((s) => s.len));
    console.log(`首次出字 +${firstTextMs}ms / 结束 +${doneMs}ms / 最终 ${finalLen} 字`);
    console.log(`气泡增长次数 ${growths}，曲线：${samples.map((s) => `${(s.ms / 1000).toFixed(1)}s:${s.len}`).join(" → ")}`);

    if (finalLen < 200) fail.push(`最终内容只有 ${finalLen} 字，技能大概没真跑`);
    // 攒批实现里增长次数 = 1（一次性刷屏）
    if (growths < 3) fail.push(`气泡只长了 ${growths} 次，等于一次性刷屏，没有实时输出`);
    if (firstTextMs === null || doneMs === null) fail.push("没等到结束态");
    else if (firstTextMs > doneMs * 0.5) {
      fail.push(`首字 +${firstTextMs}ms 已过半程（总 ${doneMs}ms），仍偏向攒批`);
    }

    // ---- 技能跑完必须交给模型收口（本轮新增）----
    // 修之前技能走独立生成器：跑完直接 [DONE]，既不带知识库/附件去问模型，也不回 diag 帧。
    // 界面上完全看不出差别（照样有一段回答），所以这里验两件落地的事实：
    //   ① 落库的那条回答里，技能产物行之后还有内容 —— 那才是模型的解读；
    //   ② 诊断面板出现且点名这次跑的技能 —— 有 diag 帧、且没把技能产出说成"本地降级文案"。
    await page.waitForTimeout(2000); // 等消息列表刷新完
    const reply = await page.evaluate(() => {
      const hit = [...document.querySelectorAll(".whitespace-pre-wrap")]
        .map((b) => b.innerText.trim())
        .filter((t) => t.includes("已识别技能"));
      return hit.at(-1) ?? "";
    });
    const markerIndex = reply.indexOf("存入 Skills 产物库");
    const tail = markerIndex < 0 ? "" : reply.slice(markerIndex).split("\n").slice(1).join("\n").trim();
    console.log(`落库回答 ${reply.length} 字；产物行之后 ${tail.length} 字：${tail.slice(0, 80).replace(/\n/g, " ")}`);
    if (!reply) fail.push("落库的回答里找不到技能输出");
    else if (markerIndex < 0) fail.push("回答里没有技能产物行，技能没跑到落库那步");
    else if (tail.length < 20) {
      // 没有可用模型配置时，后端会写一句明说"缺少模型解读"的话——那也算收口过了；
      // 什么都没有才是偏移复发（技能跑完就 DONE）。
      fail.push(`技能产物行之后只有 ${tail.length} 字，模型收口这一步没发生`);
    }

    // 面板容器没有专属 class，用标题行反查父节点：直接 locator(div, hasText) 命中的是
    // 标题本身那个 div，innerText 只有「本次生成诊断」五个字，等于什么都没验。
    const diagText = await page.evaluate(() => {
      const title = [...document.querySelectorAll("div")]
        .reverse()
        .find((d) => d.textContent?.trim() === "本次生成诊断");
      return (title?.parentElement?.innerText ?? "").replace(/\s+/g, " ").trim();
    });
    console.log(`诊断面板：${diagText || "(缺失)"}`);
    if (!diagText) fail.push("技能轮次没有诊断面板，说明 diag 帧没发");
    else {
      if (!diagText.includes(SKILL)) fail.push(`诊断面板没点名技能 ${SKILL}`);
      if (diagText.includes("返回的是本地降级文案")) {
        fail.push("技能的真实产出被标成了「本地降级文案」");
      }
    }
    if ((await page.getByText("生成失败").count()) > 0) {
      fail.push("技能跑完了却记成生成失败");
    }
  } catch (e) {
    fail.push(`异常：${e.message}`);
  } finally {
    await browser.close();
  }

  if (fail.length) {
    console.log("\n未通过：");
    for (const f of fail) console.log("  - " + f);
    process.exit(1);
  }
  console.log("\n通过：助手气泡边跑边长，技能输出实时可见，且跑完交给模型收口。");
})();
