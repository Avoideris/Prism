/**
 * §7.2 知识库向量化接大模型配置 + 维度迁移的真实浏览器取证。
 *
 * 要证的不是"端点存在"，是这条主线在真页面上走得通：
 *   本地 256 维能检索 → 换成远端配置后老切片全失效（余弦恒 0）→ 页面必须说出来
 *   → 检索必须报错而不是回空数组 → 点「重新向量化」后恢复命中、维度换成新的。
 *
 * 为什么自己起一个 embeddings 替身服务：用户那两个网关实测都不提供该接口
 * （ai.hybgzs.com → 503「无可用渠道」；wzw.pp.ua → 503 model_not_found），
 * 拿它们只能证到"报错链路通"，证不到"重算后恢复"这半条。替身跑在 127.0.0.1:8799，
 * 走的仍是 EmbeddingProvider → httpx → OpenAI 兼容 /embeddings 的真实远端代码路径。
 *
 * 前置：后端 3088 + 前端 3066 都在跑。用法：node _verify_kb_embedding.mjs
 */
import http from "node:http";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { chromium } from "playwright-core";

const WEB = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";
const EMB_PORT = 8799;
const EMB_DIM = 32; // 故意不是 256：维度不一致才是本轮要防的那个静默失效
const EMB_MODEL = "stub-embed";
const CFG_NAME = "取证-本地向量替身";
const KB_NAME = "取证-向量迁移";

// —— OpenAI 兼容 embeddings 替身：字符桶计数后归一化，词面重叠越多余弦越高 ——
function embedVector(text) {
  const v = new Array(EMB_DIM).fill(0);
  for (const ch of String(text)) v[ch.codePointAt(0) % EMB_DIM] += 1;
  const norm = Math.hypot(...v) || 1;
  return v.map((x) => x / norm);
}

function startStubServer() {
  let calls = 0;
  const server = http.createServer((req, res) => {
    if (req.method !== "POST" || !req.url.startsWith("/v1/embeddings")) {
      res.writeHead(404, { "Content-Type": "application/json" });
      res.end('{"error":"not found"}');
      return;
    }
    let body = "";
    req.on("data", (c) => (body += c));
    req.on("end", () => {
      let input = [];
      try {
        const p = JSON.parse(body);
        input = Array.isArray(p.input) ? p.input : [p.input];
      } catch {
        /* 交给下面的空数组分支 */
      }
      calls += 1;
      const data = input.map((t, i) => ({
        object: "embedding",
        index: i,
        embedding: embedVector(t),
      }));
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ object: "list", model: EMB_MODEL, data }));
    });
  });
  return new Promise((resolve) => {
    server.listen(EMB_PORT, "127.0.0.1", () =>
      resolve({ server, stats: () => calls })
    );
  });
}

const jfetch = async (token, method, url, body) => {
  const res = await fetch(`${API}${url}`, {
    method,
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await res.text();
  let json = null;
  try {
    json = JSON.parse(text);
  } catch {
    /* 非 JSON 直接看原文 */
  }
  return { status: res.status, json, text };
};

const DOC_TEXT = [
  "Prism 平台保留 pytest 的设计理念：断言用原生 assert，失败信息由重写机制给出上下文。",
  "conftest.py 承载共享 fixture 与钩子，作用域按目录层级向下继承。",
  "fixture 通过依赖注入把前置数据交给用例，scope 支持 function/class/module/session。",
  "parametrize 把同一份逻辑铺成多组数据用例，失败时能定位到具体参数组合。",
  "并行执行用 -n auto 交给 pytest-xdist，按 CPU 数拆分工作进程。",
  "报告用 --alluredir 落盘原始结果，再由 allure generate 出可视化报告。",
  "标记与筛选靠 -m 表达式，配合 pytest.ini 的 markers 声明避免拼写漂移。",
  "失败重跑用 --reruns，只对被标记的不稳定用例生效，不掩盖真实缺陷。",
].join("\n");

(async () => {
  const { server, stats } = await startStubServer();
  const login = await fetch(`${API}/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username: "admin", password: "admin123" }),
  });
  if (!login.ok) throw new Error(`登录失败 ${login.status}`);
  const token = (await login.json()).access_token;

  let fail = 0;
  const ok = (m) => console.log("  ✓", m);
  const bad = (m) => {
    console.log("  ✗", m);
    fail++;
  };

  // 替身配置：priority 999 + 非默认，免得挤进对话的故障转移链
  const created = await jfetch(token, "POST", "/ai/llm-configs", {
    name: CFG_NAME,
    provider: "custom",
    model: EMB_MODEL,
    base_url: `http://127.0.0.1:${EMB_PORT}/v1`,
    api_key: "stub-key-for-evidence",
    enabled: true,
    is_default: false,
    priority: 999,
  });
  if (created.status !== 200) throw new Error(`建替身配置失败 ${created.status} ${created.text}`);
  const cfgId = created.json.data.id;
  console.log(`替身配置 #${cfgId} → http://127.0.0.1:${EMB_PORT}/v1（${EMB_DIM} 维）`);

  const docFile = path.join(os.tmpdir(), "prism-kb-evidence.txt");
  fs.writeFileSync(docFile, DOC_TEXT, "utf8");
  // 「解析降级要说出来」那一节用的假 PDF：扩展名是 .pdf、内容是纯文本。
  // 后端按扩展名/Content-Type 判 PDF，没装 pypdf 就 UTF-8 直读并写一句 notes；
  // 装了 pypdf 则解析这份非法 PDF 必失败，写的是「pypdf 解析失败…回退 UTF-8」。
  // 两条路都必然有 notes——所以这一节不取决于本机装没装 pypdf（装了也不会静默变绿）。
  const pdfFile = path.join(os.tmpdir(), "prism-kb-evidence.pdf");
  fs.writeFileSync(pdfFile, DOC_TEXT, "utf8");
  fs.mkdirSync("shots_kb_embedding", { recursive: true });

  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  await ctx.addInitScript(`(function(){try{
    localStorage.setItem('atp_token', ${JSON.stringify(token)});
    localStorage.setItem('atp_user', JSON.stringify({id:1,username:'admin',nickname:'Admin',roles:[],permissions:['*']}));
  }catch(e){}})();`);
  const p = await ctx.newPage();

  let dialogMode = "accept";
  const dialogs = [];
  p.on("dialog", async (d) => {
    dialogs.push(d.message());
    await (dialogMode === "accept" ? d.accept() : d.dismiss());
  });
  const lastDialog = () => dialogs[dialogs.length - 1] ?? "(无弹窗)";
  /** 等一条匹配的弹窗文案。
   *
   * 不能直接读 lastDialog()：`handleRevectorize` 是先 await mutate（页面随之重渲染、
   * 告警行消失）再 alert 的，所以「告警行消失」这个信号比弹窗**早到**，
   * 紧接着读 lastDialog() 拿到的还是上一步那条 confirm。
   */
  const waitDialog = async (re, timeout = 30000) => {
    const deadline = Date.now() + timeout;
    while (Date.now() < deadline) {
      const hit = dialogs.find((m) => re.test(m));
      if (hit) return hit;
      await p.waitForTimeout(200);
    }
    return "";
  };

  let kbId = null;
  try {
    await p.goto(`${WEB}/ai/knowledge`, { waitUntil: "domcontentloaded", timeout: 90000 });
    await p.waitForSelector("[data-app-shell]", { timeout: 90000 });

    const field = (label) =>
      p
        .locator(
          `div:has(> label:text-is("${label}")) select, div:has(> label:text-is("${label}")) input, div:has(> label:text-is("${label}")) textarea`
        )
        .first();

    // —— 1. 新建弹窗里有「向量化通道」，且能选到大模型配置 ——
    console.log("1) 新建知识库：向量化通道下拉");
    await p.getByRole("button", { name: /新建知识库/ }).first().click();
    await p.waitForSelector('label:text-is("向量化通道")', { timeout: 20000 });
    const channel = field("向量化通道");
    const modelInput = field("向量模型");
    // 下拉里的远端档来自 useLLMConfigs()（SWR），比「向量化通道」这个 label 晚到。
    // 直接读 option 会读到只剩内置档的那一帧——dev 首次编译慢的时候必挂。
    // 轮询而不是固定 sleep：真的没接上时这里等满 15s 仍然报红。
    for (let i = 0; i < 60; i++) {
      const t = await channel.locator("option").allInnerTexts();
      if (t.some((x) => x.includes(CFG_NAME))) break;
      await p.waitForTimeout(250);
    }
    const options = await channel.locator("option").allInnerTexts();
    console.log("   通道选项:", options.join(" / "));
    options.some((t) => t.includes("local-hash")) ? ok("含内置 local-hash 档") : bad("缺内置档");
    options.some((t) => t.includes(CFG_NAME))
      ? ok("大模型配置已出现在通道下拉里")
      : bad(`通道下拉里找不到配置「${CFG_NAME}」`);
    (await modelInput.isDisabled())
      ? ok("内置档下向量模型输入被禁用（固定 local-hash）")
      : bad("内置档下向量模型仍可编辑");
    await field("知识库名称").fill(KB_NAME);
    await field("描述").fill("维度迁移取证用，脚本结束会自动删除");
    await p.screenshot({ path: "shots_kb_embedding/1-create-modal.png" });
    await p.getByRole("button", { name: /^创建$/ }).click();
    await p.waitForSelector(`h3:text-is("${KB_NAME}")`, { timeout: 20000 });
    ok("知识库已创建（内置 local-hash 档）");

    const bases = await jfetch(token, "GET", "/knowledge/bases");
    const mine = (bases.json?.data ?? []).filter((b) => b.name === KB_NAME);
    kbId = mine.length ? mine[mine.length - 1].id : null;
    if (!kbId) throw new Error("创建后在列表里找不到该知识库");
    console.log(`   知识库 #${kbId}`);

    // —— 2. 上传文档 → 本地 256 维向量化 ——
    console.log("2) 上传文档并本地向量化");
    await p.locator(`button:has(h3:text-is("${KB_NAME}"))`).click();
    await p.waitForSelector("text=文档管理", { timeout: 20000 });
    await p.locator('input[type="file"]').setInputFiles(docFile);
    await p.waitForSelector("text=已向量化", { timeout: 60000 });
    ok("文档状态为已向量化");
    // 「已向量化」来自文档列表的 mutate，知识库列表那一次 mutate 稍晚，行内维度要等它。
    // 用 locator 轮询而不是 waitForFunction：`:text-is()` 是 Playwright 的伪类，
    // 传进浏览器给原生 querySelector 会直接 SyntaxError。
    const srcSel = `button:has(h3:text-is("${KB_NAME}")) p.text-caption`;
    const srcText = async () => (await p.locator(srcSel).first().innerText()).trim();
    for (let i = 0; i < 60 && !/维/.test(await srcText()); i++) await p.waitForTimeout(250);
    const srcLine = await srcText();
    console.log("   向量来源行:", srcLine.trim());
    /local-hash/.test(srcLine) && /256\s*维/.test(srcLine)
      ? ok("行内显示 内置 local-hash · 256 维")
      : bad(`向量来源行不对：${srcLine.trim()}`);

    // —— 2b. 解析降级必须说出来（后端 notes → 面板常驻提示） ——
    // 这一节补的是一处"后端如实标注了、前端把它扔了"：上传接口一直返回
    // {parser, notes}，而 uploadKBDocument 以前不接返回值，那句「这份 PDF 可能是乱码」
    // 停在 HTTP 响应里没人看，文档行照样绿色「已向量化」。
    console.log("2b) 解析降级提示");
    const noteSel = "[data-kb-parse-note]";
    // 正向对照：纯文本走 utf-8 解析器、没有降级，所以**不该**有提示。
    // 没有这一条，下面那句"降级时有提示"就可能只是"这个元素恒亮"。
    (await p.locator(noteSel).count()) === 0
      ? ok("txt 正常解析：没有降级提示（对照）")
      : bad(`txt 也弹了降级提示：${await p.locator(noteSel).innerText()}`);
    await p.locator('input[type="file"]').setInputFiles(pdfFile);
    await p.waitForSelector(noteSel, { timeout: 60000 });
    const noteText = (await p.locator(noteSel).innerText()).trim();
    console.log("   降级提示:", noteText);
    /prism-kb-evidence\.pdf/.test(noteText) && /(未安装 pypdf|pypdf 解析失败)/.test(noteText)
      ? ok("PDF 降级：提示点名了文件与原因")
      : bad(`降级提示文案不对：${noteText}`);
    await p.screenshot({ path: "shots_kb_embedding/2b-parse-note.png", fullPage: true });

    // —— 3. 本地档检索命中 ——
    console.log("3) 本地档检索");
    const searchBox = p.locator('input[placeholder*="测试向量检索命中片段"]').first();
    await searchBox.fill("fixture 的作用域怎么继承");
    await p.getByRole("button", { name: /^检索$/ }).click();
    await p.waitForSelector("text=/相似度/", { timeout: 30000 });
    const hits1 = await p.locator("text=/相似度/").count();
    const meta1 = await p.locator("p", { hasText: /向量来源/ }).last().innerText();
    console.log(`   命中 ${hits1} 条 |`, meta1.trim());
    hits1 > 0 ? ok(`本地档命中 ${hits1} 条`) : bad("本地档零命中");
    /256\s*维/.test(meta1) ? ok("查询向量 256 维") : bad(`查询维度不对：${meta1.trim()}`);
    await p.screenshot({ path: "shots_kb_embedding/2-local-hit.png", fullPage: true });

    // —— 4. 改绑远端配置，但**拒绝**立刻重算 → 页面必须自己把"索引已失效"说出来 ——
    console.log("4) 改绑远端配置并拒绝重算");
    await p.locator(`button:has(h3:text-is("${KB_NAME}")) span[aria-label="编辑"]`).click();
    await p.waitForSelector('label:text-is("向量化通道")', { timeout: 20000 });
    const existingWarn = await p.locator("p", { hasText: /换向量化通道或模型名会让它们全部失效/ }).count();
    existingWarn ? ok("编辑态提示了老切片会失效") : bad("编辑态没提示老切片会失效");
    await field("向量化通道").selectOption(String(cfgId));
    const autoModel = await field("向量模型").inputValue();
    console.log("   切换通道后自动填的模型名:", autoModel);
    autoModel && autoModel !== "local-hash"
      ? ok("模型名自动切成远端模型名（绑配置却留 local-hash 后端会 400）")
      : bad(`模型名仍是 ${autoModel}`);
    await field("向量模型").fill(EMB_MODEL);
    await p.screenshot({ path: "shots_kb_embedding/3-edit-modal.png" });
    dialogMode = "dismiss"; // 先拒绝重算，专门制造"半迁移"这个危险中间态
    await p.getByRole("button", { name: /^保存$/ }).click();
    await p.waitForSelector(`[data-kb-warning="${kbId}"]`, { timeout: 30000 });
    /重新向量化/.test(lastDialog())
      ? ok("保存后弹窗询问是否立刻重算")
      : bad(`保存后没问重算：${lastDialog()}`);
    const warnText = await p.locator(`[data-kb-warning="${kbId}"]`).innerText();
    console.log("   行内告警:", warnText.trim());
    /零命中|重新向量化/.test(warnText)
      ? ok("列表行把索引失效摆了出来")
      : bad(`告警文案不对：${warnText.trim()}`);
    (await p.locator(`button:has(h3:text-is("${KB_NAME}")) span[aria-label="重新向量化"]`).count())
      ? ok("行内出现「重新向量化」入口")
      : bad("行内没有重算入口");
    await p.screenshot({ path: "shots_kb_embedding/4-stale-warning.png", fullPage: true });

    // —— 5. 半迁移态下检索必须报错，不许回空数组 ——
    console.log("5) 半迁移态检索");
    dialogMode = "accept";
    await searchBox.fill("fixture 的作用域怎么继承");
    await p.getByRole("button", { name: /^检索$/ }).click();
    await p.waitForSelector("[data-search-error]", { timeout: 30000 });
    const errText = await p.locator("[data-search-error]").innerText();
    console.log("   检索报错:", errText.trim());
    /重新向量化/.test(errText)
      ? ok("检索报错并给出「请先重新向量化」")
      : bad(`报错文案没给出路：${errText.trim()}`);
    /256/.test(errText) && new RegExp(String(EMB_DIM)).test(errText)
      ? ok(`报错里点明了两个维度（256 vs ${EMB_DIM}）`)
      : bad(`报错没点明维度：${errText.trim()}`);
    (await p.locator("text=/相似度/").count()) === 0
      ? ok("没有伪装成「无命中片段」")
      : bad("居然还显示了命中片段");
    await p.screenshot({ path: "shots_kb_embedding/5-search-blocked.png", fullPage: true });

    // —— 6. 点重新向量化 → 走真实远端 /embeddings → 恢复命中且换成新维度 ——
    console.log("6) 重新向量化");
    const callsBefore = stats();
    await p.locator(`button:has(h3:text-is("${KB_NAME}")) span[aria-label="重新向量化"]`).click();
    await p.waitForSelector(`[data-kb-warning="${kbId}"]`, { state: "detached", timeout: 60000 });
    const doneMsg = await waitDialog(/已用/);
    console.log("   重算结果弹窗:", doneMsg || "(没等到)");
    new RegExp(`${EMB_DIM}\\s*维`).test(doneMsg)
      ? ok(`重算弹窗报出 ${EMB_DIM} 维`)
      : bad(`重算弹窗没报新维度：${doneMsg || "(没等到)"}`);
    stats() > callsBefore
      ? ok(`替身服务被真实调用 ${stats() - callsBefore} 次（走的是 httpx 远端路径）`)
      : bad("替身服务没被调用，说明没真的走远端");
    ok("行内告警已消失");
    const srcLine2 = await p.locator(`button:has(h3:text-is("${KB_NAME}")) p.text-caption`).first().innerText();
    console.log("   向量来源行:", srcLine2.trim());
    new RegExp(`${EMB_DIM}\\s*维`).test(srcLine2) && srcLine2.includes(CFG_NAME)
      ? ok("向量来源行换成了替身配置 + 新维度")
      : bad(`向量来源行没更新：${srcLine2.trim()}`);

    await searchBox.fill("fixture 的作用域怎么继承");
    await p.getByRole("button", { name: /^检索$/ }).click();
    await p.waitForSelector("text=/相似度/", { timeout: 30000 });
    const hits2 = await p.locator("text=/相似度/").count();
    const meta2 = await p.locator("p", { hasText: /向量来源/ }).last().innerText();
    console.log(`   命中 ${hits2} 条 |`, meta2.trim());
    hits2 > 0 ? ok(`远端档恢复命中 ${hits2} 条`) : bad("重算后仍零命中");
    new RegExp(`${EMB_DIM}\\s*维`).test(meta2) ? ok(`查询向量 ${EMB_DIM} 维`) : bad(`查询维度不对：${meta2.trim()}`);
    (await p.locator("[data-search-error]").count()) === 0 ? ok("无残留报错") : bad("仍有报错");
    await p.screenshot({ path: "shots_kb_embedding/6-remote-hit.png", fullPage: true });

    // —— 7. 通道不可用要在上传时就拦住（停用配置） ——
    console.log("7) 通道停用后上传被拦");
    const put = await jfetch(token, "PUT", `/ai/llm-configs/${cfgId}`, {
      name: CFG_NAME,
      provider: "custom",
      model: EMB_MODEL,
      base_url: `http://127.0.0.1:${EMB_PORT}/v1`,
      enabled: false,
      is_default: false,
      priority: 999,
    });
    put.status === 200 ? ok("替身配置已停用") : bad(`停用失败 ${put.status} ${put.text}`);
    const up = await fetch(`${API}/knowledge/bases/${kbId}/documents`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
      body: (() => {
        const fd = new FormData();
        fd.append("file", new Blob([DOC_TEXT], { type: "text/plain" }), "again.txt");
        return fd;
      })(),
    });
    const upBody = await up.text();
    console.log(`   上传返回 ${up.status}:`, upBody.slice(0, 160));
    up.status === 400 && /停用/.test(upBody)
      ? ok("停用的配置上传即 400，且原因点明了「停用」")
      : bad(`停用后上传没被正确拦住：${up.status} ${upBody.slice(0, 160)}`);
  } finally {
    // 清场：留着死端点配置会挤进对话的故障转移链，留着知识库会污染后续取证
    if (kbId) await jfetch(token, "DELETE", `/knowledge/bases/${kbId}`);
    await jfetch(token, "DELETE", `/ai/llm-configs/${cfgId}`);
    await ctx.close();
    await browser.close();
    server.close();
    fs.rmSync(docFile, { force: true });
    fs.rmSync(pdfFile, { force: true });
  }

  console.log(fail === 0 ? "\n全部通过" : `\n${fail} 项失败`);
  process.exit(fail === 0 ? 0 : 1);
})();
