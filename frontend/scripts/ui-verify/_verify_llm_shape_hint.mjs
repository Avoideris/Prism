/**
 * 「认证字段 / API 格式」这两项到底管什么 —— 真页面取证（§5.23）。
 *
 * 事故背景：一条中转网关配置（黑与白 · ai.hybgzs.com）被存成 provider=claude，
 * 于是运行期发 x-api-key 打 /v1/messages，而那台网关只认 Bearer、只通
 * /v1/chat/completions —— 页面上却只看到「无效的令牌」和一个没有响应体的
 * HTTPStatusError，用户只能反复换 Key。这里断言修完之后：
 *   1. 弹窗里明说这两项不入库、运行期形态由「供应商」决定，并回显真实形态；
 *   2. 两项与供应商不一致时有警告，且写清运行期实际会发什么；
 *   3. 黑与白已是 custom（OpenAI 兼容），「获取模型」能拿到模型且无告警；
 *   4. 故意把供应商改回 claude 再点「获取模型」——要出现「认证字段选错了」的指路；
 *   5. 列表有「名称」列（以前名称是必填却不显示，同供应商多条只能靠 Base URL 认）。
 *
 * 前置：后端 3088 + 前端 3066 都在跑。用法：node _verify_llm_shape_hint.mjs
 * 全程只读不保存（不点「保存」），跑完页面数据不变。
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";

const WEB = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";
const SHOTS = "shots_llm_shape";

const login = async () => {
  const res = await fetch(`${API}/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username: "admin", password: "admin123" }),
  });
  if (!res.ok) throw new Error(`登录失败 ${res.status}`);
  return (await res.json()).access_token;
};

(async () => {
  mkdirSync(SHOTS, { recursive: true });
  const token = await login();
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  await ctx.addInitScript(`(function(){try{
    localStorage.setItem('atp_token', ${JSON.stringify(token)});
    localStorage.setItem('atp_user', JSON.stringify({id:1,username:'admin',nickname:'Admin',roles:[],permissions:['*']}));
  }catch(e){}})();`);
  const p = await ctx.newPage();
  let fail = 0;
  const ok = (m) => console.log("  ✓", m);
  const bad = (m) => { console.log("  ✗", m); fail++; };

  await p.goto(`${WEB}/ai/skills-market`, { waitUntil: "domcontentloaded", timeout: 90000 });
  await p.waitForSelector("[data-app-shell]", { timeout: 90000 });
  await p.getByRole("button", { name: /大模型配置/ }).click();

  const field = (label) =>
    p.locator(`div:has(> label:text-is("${label}")) select, div:has(> label:text-is("${label}")) input`).first();
  const shapeNote = p.locator("p", { hasText: /只是「反查供应商」的输入/ }).first();
  const shapeWarn = p.locator("p", { hasText: /与供应商「.*」的实际形态不一致/ }).first();

  // —— 1. 库里那条黑与白已经不是 claude 了 ——
  console.log("1) 黑与白这条配置的落库形态:");
  // 按网关域名定位（域名比中文名更稳），再单独断言「名称」列把备注名显示出来了
  const row = p.locator("tr", { hasText: "ai.hybgzs.com" }).first();
  await row.waitFor({ timeout: 30000 });
  const rowText = (await row.innerText()).replace(/\s+/g, " ");
  console.log("   行:", rowText);
  /custom/.test(rowText) ? ok("provider 已是 custom（OpenAI 兼容）") : bad("provider 仍不是 custom");
  /z-ai\/glm-5\.2/.test(rowText) ? ok("模型名保持不变") : bad("模型名被改动了");
  // 名称列：弹窗里名称是必填的，列表以前却不显示，同供应商多条中转只能靠 Base URL 认
  (await p.locator("th", { hasText: /^名称$/ }).count()) > 0
    ? ok("表头有「名称」列")
    : bad("表头没有「名称」列");
  /黑与白/.test(rowText) ? ok("行里显示出自己起的名字「黑与白」") : bad("名称列没显示出备注名");
  await p.screenshot({ path: `${SHOTS}/0-model-list.png` });

  // —— 2. 新增弹窗：说明文案 + 运行期形态回显 ——
  console.log("2) 新增弹窗里的说明与运行期形态回显:");
  await p.getByRole("button", { name: /新增模型/ }).first().click();
  await p.waitForSelector("text=API 地址", { timeout: 20000 });
  const noteText = (await shapeNote.innerText()).replace(/\s+/g, " ");
  console.log("   说明:", noteText);
  /本身不入库/.test(noteText) ? ok("说清了这两项不入库") : bad("没说这两项不入库");
  /OpenAI/.test(noteText) && /Bearer/.test(noteText)
    ? ok("回显了 OpenAI 供应商的真实形态（Bearer）")
    : bad("没回显当前供应商的运行期形态");
  (await shapeWarn.count()) === 0 ? ok("形态一致时无告警") : bad("形态一致却出现告警");
  await p.screenshot({ path: `${SHOTS}/1-new-dialog-note.png` });

  // —— 3. 形态与供应商不一致 → 必须告警并写清运行期实际形态 ——
  console.log("3) 供应商=claude 但认证字段选 bearer:");
  await field("提供商").selectOption("claude");
  await p.waitForTimeout(400);
  await field("认证字段").selectOption("bearer");
  await p.waitForTimeout(1500); // 等反查回来（会命中 claude，与当前一致 → 不改表单）
  const provAfter = await field("提供商").inputValue();
  const authAfter = await field("认证字段").inputValue();
  console.log("   provider =", provAfter, "| 认证字段 =", authAfter);
  if ((await shapeWarn.count()) > 0) {
    const warnText = (await shapeWarn.innerText()).replace(/\s+/g, " ");
    console.log("   告警:", warnText);
    ok("出现形态不一致告警");
    /x-api-key/.test(warnText) ? ok("写明运行期实际发 x-api-key") : bad("没写运行期实际发什么头");
    /v1\/messages/.test(warnText) ? ok("写明运行期实际打 v1/messages") : bad("没写运行期实际打哪个路径");
    /供应商/.test(warnText) ? ok("指路到「供应商」下拉") : bad("没指路怎么改");
  } else {
    bad("选了 bearer 却仍按 claude 发请求，页面没有任何提示");
  }
  await p.screenshot({ path: `${SHOTS}/2-shape-mismatch-warn.png` });
  await p.keyboard.press("Escape");

  // —— 4. 编辑黑与白：获取模型应该直接成功且无告警 ——
  console.log("4) 编辑黑与白 → 获取模型:");
  await row.locator('button[aria-label="编辑"]').click();
  await p.waitForSelector("text=API 地址", { timeout: 20000 });
  const editNote = (await shapeNote.innerText()).replace(/\s+/g, " ");
  console.log("   说明:", editNote);
  /chat\/completions/.test(editNote) ? ok("回显运行期打 chat/completions") : bad("没回显运行期路径");
  await p.getByRole("button", { name: /获取模型/ }).click();
  const gotModels = p.locator("p", { hasText: /已获取 \d+ 个模型/ }).first();
  await gotModels.waitFor({ timeout: 60000 }).catch(() => {});
  if (await gotModels.count()) {
    console.log("   ", (await gotModels.innerText()).trim());
    ok("获取模型成功（连得上了）");
  } else {
    bad("获取模型没成功");
  }
  const warnNow = p.locator("p", { hasText: /认证字段.*选错/ });
  (await warnNow.count()) === 0 ? ok("形态正确时不出认证告警") : bad("形态正确却报认证告警");
  await p.screenshot({ path: `${SHOTS}/3-hyb-discover-ok.png` });

  // —— 5. 把供应商改回 claude 再获取 → 要指出"认证字段选错了" ——
  console.log("5) 同一条配置改回 claude 后获取模型:");
  await field("提供商").selectOption("claude");
  await p.waitForTimeout(500);
  await p.getByRole("button", { name: /获取模型/ }).click();
  const authHint = p.locator("p", { hasText: /认证字段.*选错/ }).first();
  await authHint.waitFor({ timeout: 60000 }).catch(() => {});
  if (await authHint.count()) {
    const t = (await authHint.innerText()).replace(/\s+/g, " ");
    console.log("   提示:", t);
    ok("给出了「认证字段选错」的真因");
    /bearer/i.test(t) ? ok("指明该地址认的是 bearer") : bad("没指明认哪种头");
    /自定义 OpenAI 兼容网关/.test(t) ? ok("指路到该改成哪个供应商") : bad("没指路改供应商");
  } else {
    bad("形态发错却没有任何指路（用户只会看到 401 无效的令牌）");
  }
  await p.screenshot({ path: `${SHOTS}/4-auth-hint.png` });

  await p.keyboard.press("Escape"); // 不保存，库里数据保持不变
  await ctx.close();
  await browser.close();
  console.log(fail === 0 ? "\n全部通过" : `\n${fail} 项失败`);
  process.exit(fail === 0 ? 0 : 1);
})();
