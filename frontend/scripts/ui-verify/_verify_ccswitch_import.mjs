/**
 * cc-switch 导入的取证：预览 → 勾选 → 落库 → 再预览，全程盯住三件事。
 *
 * ① **明文密钥一个字符都不能出现在前端**。这条最要紧也最容易悄悄坏：后端往返回体里
 *    多加一个 `api_key` 字段，页面上完全看不出来（表格只渲染掩码列），但密钥已经躺在
 *    浏览器的网络面板、SWR 缓存和任何 devtools 扩展能读到的地方了。所以既扫 DOM 文本，
 *    也扫导入端点**真实响应体**——只扫 DOM 会漏掉"传了但没渲染"这种形态。
 * ② **重复导入不能生出孪生配置**。cc-switch 是"切模型"的工具，用户一天点开好几次；
 *    导入按 source_ref 去重，坏了的话故障转移链上会多出重复节点——调用失败时白等一轮超时。
 * ③ **不支持的条目要如实报数**。真机 cc-switch 里还躺着 codex/gemini，一声不响地少列
 *    几条，用户只会以为平台读漏了，转头去查一个不存在的 bug。
 *
 * 造一份**临时假库**来验，绝不碰 ~/.cc-switch/cc-switch.db：那是用户切模型的命门，
 * 而且它自己正跑着（WAL）。假库放在主目录下的独立文件夹里——后端的路径闸门要求
 * 待读文件必须在 `Path.home()` 之内，放 os.tmpdir() 会被正确地拒掉。
 *
 * 假库里刻意混进四种形态：能导的 claude、缺模型名的 claude（对应真机那条"百倍"）、
 * openclaw、以及 codex/gemini。少任何一种就验不出对应分支。
 *
 * 前置：后端 3088 + 前端 3066 都在跑。
 * 用法：node _verify_ccswitch_import.mjs
 */
import { chromium } from "playwright-core";
import { DatabaseSync } from "node:sqlite";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { realToken, seedScript } from "./_auth.mjs";

const WEB = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";
const OUT = "screens";

// 哨兵串：出现在 DOM 或响应体里就是泄漏。刻意不含 "sk-ant-" 之外的常见前缀片段，
// 免得跟掩码串（sk-ant…）自身混淆。
const SECRET_CLAUDE = "sk-ant-A0RESTOFSECRETMUSTNEVERLEAK";
const SECRET_OPENCLAW = "sk-ocw-B1RESTOFSECRETMUSTNEVERLEAK";
const LEAK_MARKS = ["RESTOFSECRETMUSTNEVERLEAK", SECRET_CLAUDE, SECRET_OPENCLAW];

const api = async (token, p, init = {}) => {
  const r = await fetch(API + p, {
    ...init,
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json", ...(init.headers || {}) },
  });
  return (await r.json()).data;
};

/** 造假库。schema 按真机 cc-switch 的列来，多余列不建（后端只 SELECT 用得上的那几列）。 */
function makeFakeDb() {
  const dir = path.join(os.homedir(), ".cc-switch-prism-verify");
  fs.rmSync(dir, { recursive: true, force: true });
  fs.mkdirSync(dir, { recursive: true });
  const file = path.join(dir, "cc-switch.db");

  const db = new DatabaseSync(file);
  db.exec(
    `CREATE TABLE providers (id TEXT, app_type TEXT, name TEXT, settings_config TEXT,
       website_url TEXT, meta TEXT, in_failover_queue INTEGER, sort_index INTEGER);
     CREATE TABLE proxy_config (app_type TEXT, proxy_enabled INTEGER, listen_address TEXT,
       listen_port INTEGER, enabled INTEGER, auto_failover_enabled INTEGER);`
  );
  const ins = db.prepare(
    `INSERT INTO providers (id, app_type, name, settings_config, meta, in_failover_queue, sort_index)
     VALUES (?,?,?,?,?,?,?)`
  );
  const claudeEnv = (extra) =>
    JSON.stringify({ env: { ANTHROPIC_BASE_URL: "https://relay-verify.example.com/v1", ANTHROPIC_AUTH_TOKEN: SECRET_CLAUDE, ...extra } });

  ins.run("v-ok", "claude", "取证中转A", claudeEnv({ ANTHROPIC_MODEL: "claude-opus-5" }), "{}", 1, 0);
  // 缺 ANTHROPIC_MODEL：真机上那条名叫"百倍"的中转就是这形态，必须被判"需处理"
  ins.run("v-nomodel", "claude", "取证缺模型", claudeEnv({}), "{}", 0, null);
  ins.run(
    "v-ocw", "openclaw", "取证网关B",
    JSON.stringify({
      baseUrl: "https://ocw-verify.example.com",
      apiKey: SECRET_OPENCLAW,
      api: "anthropic-messages",
      models: [{ id: "claude-sonnet-5" }],
    }),
    JSON.stringify({ customUserAgent: "claude-cli/1.0.60" }), 1, 1
  );
  ins.run("v-codex", "codex", "取证 codex", "{}", "{}", 0, null);
  ins.run("v-gemini", "gemini", "取证 gemini", "{}", "{}", 0, null);
  // proxy_enabled=1 / enabled=0：与真机当前状态一致——"配置在但主开关没开"
  db.prepare("INSERT INTO proxy_config VALUES (?,?,?,?,?,?)").run("claude", 1, "127.0.0.1", 15721, 0, 0);
  db.close();
  return { dir, file };
}

(async () => {
  const token = await realToken();
  const fail = [];
  const { dir, file } = makeFakeDb();
  const before = new Set((await api(token, "/ai/llm-configs")).map((c) => c.id));
  const defaultBefore = (await api(token, "/ai/llm-configs")).find((c) => c.is_default)?.id ?? null;
  console.log(`假库：${file}（导入前已有 ${before.size} 条配置，默认项 #${defaultBefore}）`);

  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 960 } });
  await ctx.addInitScript(seedScript({ token, theme: "light", material: "solid" }));
  const page = await ctx.newPage();

  // 抓导入端点的真实响应体：DOM 里没渲染 ≠ 没传过来
  const bodies = [];
  page.on("response", async (res) => {
    if (!res.url().includes("/import/cc-switch")) return;
    try {
      bodies.push(await res.text());
    } catch {
      /* 响应已被丢弃 */
    }
  });

  try {
    fs.mkdirSync(OUT, { recursive: true });
    await page.goto(`${WEB}/ai/skills-market`, { waitUntil: "networkidle" });
    await page.getByRole("button", { name: "大模型配置" }).click();
    await page.getByRole("button", { name: /从 cc-switch 导入/ }).first().click();

    const modal = page.locator("text=从 cc-switch 导入大模型配置").first();
    await modal.waitFor({ timeout: 10_000 });

    // 指向假库并重读（默认路径指向真库，取证不能读它）
    await page.getByPlaceholder(/cc-switch/).fill(file);
    await page.getByRole("button", { name: "重新读取" }).click();
    await page.getByText("取证中转A").first().waitFor({ timeout: 20_000 });

    // ---- 存在锚点：先证明该渲染的都渲染了，缺失类断言才有意义 ----
    const bodyText = await page.evaluate(() => document.body.innerText);
    const need = [
      ["明文存储", "密钥明文存储的风险提示"],
      ["取证中转A", "可导入的 claude 条目"],
      ["取证网关B", "openclaw 条目"],
      ["取证缺模型", "缺模型名的条目"],
      ["需处理", "缺字段条目的状态标记"],
      ["sk-ant…", "掩码后的密钥"],
      ["codex 1 条", "被收窄掉的 codex 报数"],
      ["gemini 1 条", "被收窄掉的 gemini 报数"],
      ["同时加入 cc-switch 本地代理", "代理底座开关"],
      ["connect refused", "代理主开关没开的原因提示"],
    ];
    for (const [needle, what] of need) {
      if (!bodyText.includes(needle)) fail.push(`预览里缺【${what}】：找不到 "${needle}"`);
    }
    if (!bodyText.includes("共 3 条")) {
      fail.push(`条目总数不是 3（codex/gemini 应被收窄掉）：${bodyText.match(/共 \d+ 条/)?.[0]}`);
    }

    // ---- 缺失类断言：明文密钥 ----
    for (const mark of LEAK_MARKS) {
      if (bodyText.includes(mark)) fail.push(`DOM 文本里出现了明文密钥片段 "${mark}"`);
      const inHtml = (await page.content()).includes(mark);
      if (inHtml) fail.push(`页面 HTML 里出现了明文密钥片段 "${mark}"`);
      if (bodies.some((b) => b.includes(mark))) {
        fail.push(`导入端点的响应体里带了明文密钥片段 "${mark}"（DOM 没渲染但已经传下来了）`);
      }
    }

    // 缺字段的条目不允许勾选：勾了必然导进一条调不通的配置
    const nomodelBox = page.locator("input[type=checkbox][aria-label='选择 取证缺模型']");
    if (!(await nomodelBox.isDisabled())) fail.push("「需处理」条目的勾选框没禁用");
    const okBox = page.locator("input[type=checkbox][aria-label='选择 取证中转A']");
    if (!(await okBox.isChecked())) fail.push("可导入条目没有默认勾选");

    await page.screenshot({ path: `${OUT}/ccswitch-import-1440.png`, fullPage: false });

    // ---- 落库 ----
    await page.getByRole("button", { name: /导入所选 2 项/ }).click();
    await page.getByText(/已导入 2 条/).first().waitFor({ timeout: 20_000 });

    const after = await api(token, "/ai/llm-configs");
    const created = after.filter((c) => !before.has(c.id));
    if (created.length !== 2) fail.push(`应新增 2 条配置，实际 ${created.length} 条`);
    if (created.some((c) => c.source !== "cc-switch")) fail.push("新增配置没打上 source=cc-switch");
    if (created.some((c) => c.base_url.endsWith("/v1"))) {
      fail.push(`地址尾部 /v1 没剥掉，运行时会拼成 /v1/v1/messages：${created.map((c) => c.base_url)}`);
    }
    if (created.some((c) => c.is_default)) fail.push("导入项抢了默认模型");
    const defaultAfter = after.find((c) => c.is_default)?.id ?? null;
    if (defaultAfter !== defaultBefore) fail.push(`默认项被改动了：#${defaultBefore} → #${defaultAfter}`);
    // has_key 是列表接口唯一的密钥呈现方式；真值说明明文确实入库了（这是导入的目的）
    if (created.some((c) => c.has_key === false)) fail.push("导入的配置没带上密钥");

    // ---- 再预览：同一批不能再算"可导入" ----
    await page.getByRole("button", { name: "重新读取" }).click();
    await page.getByText(/共 3 条/).first().waitFor({ timeout: 20_000 });
    await page.waitForFunction(
      () => (document.body.innerText.match(/已存在/g) || []).length >= 2,
      null,
      { timeout: 20_000 }
    ).catch(() => {});
    const second = await page.evaluate(() => document.body.innerText);
    if (!/可导入 0/.test(second)) {
      fail.push(`二次预览仍有可导入项（去重失效）：${second.match(/共 3 条[^\n]*/)?.[0]}`);
    }
    if (!second.includes("已存在")) fail.push("二次预览没把已导入的标成「已存在」");
    const afterSecond = await api(token, "/ai/llm-configs");
    if (afterSecond.length !== after.length) {
      fail.push(`二次预览竟然改了库：${after.length} → ${afterSecond.length} 条`);
    }

    // 列表里要有来源标（页面上能分辨哪几条是导入来的）
    await page.keyboard.press("Escape");
    await page.waitForTimeout(300);
    const listText = await page.evaluate(() => document.body.innerText);
    if (!listText.includes("cc-switch")) fail.push("配置列表里没有 cc-switch 来源标");

    // ---- 窄屏 ----
    await page.setViewportSize({ width: 390, height: 844 });
    await page.getByRole("button", { name: /从 cc-switch 导入/ }).first().click();
    await page.getByPlaceholder(/cc-switch/).fill(file);
    await page.getByRole("button", { name: "重新读取" }).click();
    await page.getByText("取证中转A").first().waitFor({ timeout: 20_000 });
    const narrow = await page.evaluate(() => ({
      text: document.body.innerText,
      overflowX: document.documentElement.scrollWidth > window.innerWidth + 1,
    }));
    if (!narrow.text.includes("明文存储")) fail.push("390 宽下风险提示不可见");
    if (narrow.overflowX) fail.push("390 宽下横向溢出（预览表格没有被容器裹住）");
    for (const mark of LEAK_MARKS) {
      if (narrow.text.includes(mark)) fail.push(`390 宽下出现明文密钥片段 "${mark}"`);
    }
    await page.screenshot({ path: `${OUT}/ccswitch-import-390.png`, fullPage: false });
  } catch (e) {
    fail.push(`异常：${e.message}`);
  } finally {
    await browser.close();
    // 清场：删掉本次导入的配置 + 假库（真库全程只读都没碰过）
    const now = await api(token, "/ai/llm-configs").catch(() => []);
    for (const c of now.filter((x) => !before.has(x.id))) {
      await api(token, `/ai/llm-configs/${c.id}`, { method: "DELETE" }).catch(() => {});
    }
    fs.rmSync(dir, { recursive: true, force: true });
    console.log("（取证配置与假库已清理）");
  }

  if (fail.length) {
    console.log("\n未通过：");
    for (const f of fail) console.log("  - " + f);
    process.exit(1);
  }
  console.log("\n通过：预览掩码、勾选闸门、去重、收窄报数、代理提示均成立，明文密钥未泄漏。");
  console.log(`截图：${OUT}/ccswitch-import-1440.png、${OUT}/ccswitch-import-390.png`);
})();
