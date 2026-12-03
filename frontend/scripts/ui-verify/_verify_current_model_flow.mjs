/**
 * 「把本机在用的模型写进 Skills 市场→大模型配置，再用它在 AI 对话里答话」整链取证。
 *
 * 为什么要真走 UI：这条链有两处只在浏览器里才会暴露的断头——
 *   1. 新增弹窗的「提供商」决定运行期 protocol/认证头，而 base_url/认证字段失焦时会触发
 *      反查供应商；反查若覆盖了手选的供应商，Key 就会被打到官方地址而不是中转网关。
 *   2. 顶栏选中的配置必须随 `POST /ai/chat` 上行，否则平台会按 is_default/priority
 *      自选另一条配置作答，页面上却显示得像选中项生效了（见 _verify_chat_model_bind.mjs）。
 *
 * 断言四层，缺一层都能被"看起来能聊"糊过去：
 *   ① 配置真落库（provider/base_url/has_key/enabled）；
 *   ② 对话正文带上了本轮约定的口令（证明是真实模型答的，不是本地降级文案）；
 *   ③ 诊断面板写的「实际使用」是这条新配置 + 这个模型（排除故障转移到别条配置）；
 *   ④ assistant 消息落库的 model/provider 指向这条配置（内存态诊断刷新即没，落库才可查）。
 *
 * API Key 从 pi 的 models.json 现读现填，不写进本文件、也不打印：仓库里不留密钥。
 * 刻意**不勾「设为默认」**：默认项会改变知识库向量化、用例生成等所有 AI 功能的取模型行为，
 * 超出"用这个模型聊一次"的范围；本脚本走顶栏显式选中那条路。
 *
 * 前置：后端 3088 + 前端 3066 都在跑（start.bat）。
 * 用法：node scripts/ui-verify/_verify_current_model_flow.mjs   （cwd = frontend/）
 */
import fs from "node:fs";
import { chromium } from "playwright-core";
import { realToken, seedScript } from "./_auth.mjs";

const WEB = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";
const SHOTS = "scripts/ui-verify/shots_current_model";

const PI_MODELS = "C:/Users/LH/.pi/agent/models.json";
const PI_PROVIDER = process.env.PI_PROVIDER || "anthropic-justwoker";
const PI_MODEL = process.env.PI_MODEL || "claude-opus-5";

const CFG_NAME = `当前模型 ${PI_MODEL} (${PI_PROVIDER})`;
const MARK = "PRISM_LINK_OK";
const PROMPT = `只回复这一个词，不要任何其它内容：${MARK}`;

const fail = [];
const say = (s) => console.log(s);

/** pi 的 provider 配置：中转地址 / Key / 伪装 UA 都在这里，脚本只读不打印 Key。 */
function readPiProvider() {
  const raw = JSON.parse(fs.readFileSync(PI_MODELS, "utf8"));
  const p = raw?.providers?.[PI_PROVIDER];
  if (!p) throw new Error(`models.json 里没有 provider "${PI_PROVIDER}"`);
  if (!p.apiKey) throw new Error(`provider "${PI_PROVIDER}" 没有 apiKey`);
  if (!p.baseUrl) throw new Error(`provider "${PI_PROVIDER}" 没有 baseUrl`);
  return {
    baseUrl: String(p.baseUrl).replace(/\/+$/, ""),
    apiKey: String(p.apiKey),
    userAgent: p.headers?.["user-agent"] || "",
    api: p.api,
  };
}

const api = async (token, path, init = {}) => {
  const r = await fetch(API + path, {
    ...init,
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json", ...(init.headers || {}) },
  });
  const body = await r.json().catch(() => null);
  if (!r.ok) throw new Error(`${init.method || "GET"} ${path} → ${r.status} ${JSON.stringify(body)}`);
  return body?.data;
};

(async () => {
  fs.mkdirSync(SHOTS, { recursive: true });
  const pi = readPiProvider();
  say(`pi 当前模型：${PI_PROVIDER} / ${PI_MODEL} · ${pi.baseUrl} · api=${pi.api}`);
  // anthropic-messages 形态对应平台的「Anthropic 兼容网关/中转」预设（protocol=anthropic，
  // x-api-key + /v1/messages）。走官方 claude 预设会把没填地址的情况静默打到 api.anthropic.com。
  const provider = pi.api === "anthropic-messages" ? "claude_compatible" : "custom";

  const token = await realToken();
  if (token === "fake-dev-token") {
    console.error("后端 3088 没起（登录拿不到真 token），本脚本必须真登录");
    process.exit(1);
  }

  // 幂等：同名旧配置先删，保证每次都真的走一遍"新增"路径
  for (const c of (await api(token, "/ai/llm-configs")).filter((c) => c.name === CFG_NAME)) {
    await api(token, `/ai/llm-configs/${c.id}`, { method: "DELETE" });
    say(`（清掉上一轮同名配置 #${c.id}）`);
  }
  const sessionsBefore = new Set((await api(token, "/ai/sessions")).map((s) => s.id));

  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 960 } });
  await ctx.addInitScript(seedScript({ token, theme: "light", material: "solid" }));
  const page = await ctx.newPage();

  let sentBody = null;
  page.on("request", (req) => {
    if (req.method() === "POST" && req.url().includes("/api/v1/ai/chat")) {
      try {
        sentBody = JSON.parse(req.postData() || "{}");
      } catch {
        sentBody = { _unparsable: true };
      }
    }
  });

  let created = null;
  let sessionId = null;

  try {
    /* ————————— ① Skills 市场 → 大模型配置 → 新增 ————————— */
    await page.goto(`${WEB}/ai/skills-market`, { waitUntil: "networkidle" });
    await page.getByRole("button", { name: "大模型配置" }).click();
    await page.getByRole("button", { name: /新增模型/ }).click();

    const panel = page.locator("[data-modal-panel]").last();
    await panel.waitFor({ state: "visible", timeout: 15_000 });

    await panel.getByPlaceholder("如:默认 GPT-4o").fill(CFG_NAME);
    // 先切供应商：切换会把 base_url 同步成该预设的默认值（claude_compatible 是空串），
    // 顺序反了刚填的地址会被清掉。
    await panel.locator("select").first().selectOption(provider);
    await panel.locator('input[list="llm-model-options"]').fill(PI_MODEL);
    await panel.getByPlaceholder("https://api.example.com/v1").fill(pi.baseUrl);
    await panel.locator('input[type="password"]').fill(pi.apiKey);
    if (pi.userAgent) await panel.getByPlaceholder("留空使用 Prism/1.0").fill(pi.userAgent);

    // 地址/Key 失焦会触发「反查供应商」：手选过供应商时它只该提示、不该覆盖
    await panel.locator('input[list="llm-model-options"]').click();
    await page.waitForTimeout(1200);
    const providerAfterMatch = await panel.locator("select").first().inputValue();
    const urlAfterMatch = await panel.getByPlaceholder("https://api.example.com/v1").inputValue();
    if (providerAfterMatch !== provider) {
      fail.push(`反查供应商把手选的 ${provider} 覆盖成了 ${providerAfterMatch}`);
    }
    if (urlAfterMatch !== pi.baseUrl) fail.push(`反查供应商把地址改成了 ${urlAfterMatch}`);

    await panel.screenshot({ path: `${SHOTS}/01-model-form.png` });
    await panel.getByRole("button", { name: "保存" }).click();
    await panel.waitFor({ state: "detached", timeout: 20_000 });

    const configs = await api(token, "/ai/llm-configs");
    created = configs.find((c) => c.name === CFG_NAME);
    if (!created) {
      fail.push("保存后 /ai/llm-configs 里没有这条配置");
      throw new Error("配置没落库，后面的对话取证无从谈起");
    }
    say(
      `配置已落库 #${created.id} provider=${created.provider} model=${created.model} ` +
        `base_url=${created.base_url} has_key=${created.has_key} enabled=${created.enabled} ` +
        `is_default=${created.is_default}`
    );
    if (created.provider !== provider) fail.push(`落库 provider=${created.provider}，应为 ${provider}`);
    if (created.model !== PI_MODEL) fail.push(`落库 model=${created.model}，应为 ${PI_MODEL}`);
    if (created.base_url !== pi.baseUrl) fail.push(`落库 base_url=${created.base_url}，应为 ${pi.baseUrl}`);
    if (!created.has_key) fail.push("落库后 has_key=false，Key 没存进去");
    if (!created.enabled) fail.push("落库后 enabled=0，对话里选不到");

    // 列表里那一行也要看得见（表格渲染断头同样能让"落库了但页面上没有"）
    const row = page.locator("tr", { hasText: CFG_NAME }).first();
    if (!(await row.count())) fail.push("大模型配置列表里看不到新增的那一行");
    else say(`列表行：${(await row.innerText()).replace(/\s+/g, " ")}`);
    await page.screenshot({ path: `${SHOTS}/02-model-list.png`, fullPage: true });

    /* ————————— ② AI 对话：显式选中这条配置发一句 ————————— */
    await page.goto(`${WEB}/ai/chat`, { waitUntil: "networkidle" });
    await page.getByRole("button", { name: /新建对话/ }).click();
    await page.getByLabel("选择大模型").selectOption(String(created.id));

    const input = page.locator("textarea");
    await input.click();
    await input.fill(PROMPT);
    await input.press("Enter");

    // 「思考中」只在首个字之前显示：等它消失只能证明流**开始**了，不能证明流收尾了
    // ——第一版就在这儿翻车，截图停在流式中途，诊断面板还没渲染就断言了它不存在。
    // 收尾判据改取面板本身：它的渲染条件是 `!sending && activeDiag`，两件事都成立才出现。
    const diag = page.locator("text=本次生成诊断").locator("..").first();
    await diag
      .waitFor({ state: "visible", timeout: 240_000 })
      .catch(() => fail.push("等了 240s 没等到「本次生成诊断」面板（流没收尾，或 diag 帧没到）"));

    if (!sentBody) fail.push("没抓到 POST /ai/chat 请求");
    else if (sentBody.llm_config_id !== created.id) {
      fail.push(`请求体 llm_config_id=${JSON.stringify(sentBody.llm_config_id)}，应为 ${created.id}`);
    } else say(`请求体已带 llm_config_id=${sentBody.llm_config_id}`);

    // ③ 诊断面板：实际答话的是谁
    if (await diag.count()) {
      await diag.scrollIntoViewIfNeeded().catch(() => {});
      const diagText = (await diag.innerText()).replace(/\s+/g, " ");
      say(`诊断面板：${diagText}`);
      if (!diagText.includes(`实际使用：${CFG_NAME} · ${PI_MODEL}`)) {
        fail.push(`诊断面板没写「实际使用：${CFG_NAME} · ${PI_MODEL}」——可能故障转移到了别条配置`);
      }
    }

    // 收尾后含口令的气泡应为 2（提问 1 + 回答 1）：流式中途乐观消息与落库消息并存过一帧，
    // 收尾若没把乐观那条摘掉，页面会一直挂着两条一样的提问。
    const echoed = await page.locator(`text=${MARK}`).count();
    say(`收尾后含口令的气泡数：${echoed}（预期 2）`);
    if (echoed > 2) fail.push(`收尾后含口令的气泡有 ${echoed} 个，提问被重复渲染了`);

    await page.screenshot({ path: `${SHOTS}/03-chat-reply.png`, fullPage: true });


    /* ————————— ④ 落库的 assistant 消息 ————————— */
    const sessions = await api(token, "/ai/sessions");
    sessionId = sessions.find((s) => !sessionsBefore.has(s.id))?.id ?? null;
    if (!sessionId) {
      fail.push("会话列表里找不到本轮新建的会话");
    } else {
      const msgs = await api(token, `/ai/sessions/${sessionId}/messages`);
      const list = Array.isArray(msgs) ? msgs : msgs?.items ?? [];
      const answer = [...list].reverse().find((m) => m.role === "assistant");
      if (!answer) fail.push(`会话 ${sessionId} 里没有 assistant 消息`);
      else {
        const text = String(answer.content || "");
        say(
          `落库回复：model=${answer.model} provider=${answer.provider} ` +
            `duration=${answer.duration_ms}ms 正文=${JSON.stringify(text.slice(0, 120))}`
        );
        if (text.includes("【本地降级模式】")) fail.push("回复是本地降级文案，没走到真实模型");
        if (text.includes("【模型调用失败】")) fail.push(`模型调用失败：${text.slice(0, 200)}`);
        if (!text.includes(MARK)) fail.push(`回复正文里没有约定口令 ${MARK}`);
        if (answer.model !== PI_MODEL) fail.push(`落库 model=${answer.model}，应为 ${PI_MODEL}`);
        if (answer.provider !== provider) fail.push(`落库 provider=${answer.provider}，应为 ${provider}`);
      }
    }
  } catch (e) {
    fail.push(`异常：${e.message}`);
  } finally {
    await browser.close().catch(() => {});
  }

  say(`\n取证图：${SHOTS}/01-model-form.png · 02-model-list.png · 03-chat-reply.png`);
  if (created) say(`保留的配置：#${created.id} ${CFG_NAME}`);
  if (sessionId) say(`保留的会话：#${sessionId}（页面上可直接翻看这轮对话）`);

  if (fail.length) {
    console.error("\n❌ 未通过：");
    fail.forEach((f) => console.error("  - " + f));
    process.exit(1);
  }
  console.log(`\n✅ 通过：${CFG_NAME} 写进大模型配置后，AI 对话确实由它答话（${PI_MODEL}）。`);
})();
