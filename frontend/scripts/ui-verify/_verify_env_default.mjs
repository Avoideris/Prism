/**
 * 「新建执行」的环境下拉默认值取证（2026-08-22 报障的预防侧）。
 *
 * 报障那次执行 `env_id = None`：下拉默认是「不指定」，而 base_url 只有选了环境才有值
 * （后端 `build_plan` 里 `base_url = ""`，仅 env_id 非空时才填），接口资产存的又是相对
 * 路径——于是人第一次点执行就必然拼不出完整 URL。后端那侧已改成给诊断（见
 * `backend/scripts/e2e_missing_base_url.py`），这里钉的是**不再走到那一步**：
 *
 *   ① 弹窗一开，环境下拉默认选中项目的第一个环境，不是「不指定」
 *   ② 选中值是真的环境 id（与 API 返回的第一个环境对上，不只是"非空"）
 *   ③ 手动改成「不指定」时，下面出现那句代价说明——默认值救得了新手，
 *      但故意选「不指定」的人也得知道会怎样
 *   ④ 改回环境后说明消失（不是一出现就赖着）
 *
 * 只造读、不造数：本脚本不跑执行、不建任何资产，所以没有 finally 清理段。
 *
 * 前置：前端 3066 + 后端 3088 都在跑，且库里至少有一个项目、该项目下至少有一个环境。
 * 用法：node scripts/ui-verify/_verify_env_default.mjs
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { realToken, seedScript } from "./_auth.mjs";

const WEB = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";
const OUT = new URL("./shots_envdefault/", import.meta.url).pathname.replace(/^\//, "");

const fail = [];
const ok = (label, cond, detail = "") => {
  console.log((cond ? "  [OK]   " : "  [FAIL] ") + label + (detail ? `  -> ${detail}` : ""));
  if (!cond) fail.push(label);
};

const unwrap = (b) =>
  Array.isArray(b) ? b : b?.items || b?.data?.items || (Array.isArray(b?.data) ? b.data : []);

const HINT = "不指定环境时没有 base_url";

(async () => {
  mkdirSync(OUT, { recursive: true });
  const token = await realToken();
  const auth = { Authorization: `Bearer ${token}` };

  const projects = unwrap(await (await fetch(`${API}/projects`, { headers: auth })).json());
  if (!projects.length) {
    console.log("库里一个项目都没有，先建一个项目再跑本门禁。");
    process.exit(1);
  }
  // 页面的项目下拉默认取 projects[0]，这里必须跟它同一个
  const pid = projects[0].id;
  const envs = unwrap(
    await (await fetch(`${API}/projects/${pid}/environments`, { headers: auth })).json()
  );
  console.log(`项目 #${pid} ${projects[0].name}    环境 ${envs.length} 个`);
  if (!envs.length) {
    console.log("该项目下没有环境，默认值测不了（先建一个环境）。");
    process.exit(1);
  }

  const browser = await chromium.launch();
  try {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    await ctx.addInitScript(seedScript({ token, theme: "light", material: "solid" }));
    const page = await ctx.newPage();
    await page.goto(`${WEB}/execution/records`, { waitUntil: "domcontentloaded", timeout: 60000 });
    await page.getByRole("button", { name: "新建执行" }).click();
    const dlg = page.locator('[role="dialog"]').first();
    await dlg.locator("select").first().waitFor({ timeout: 20000 });

    // 环境下拉：选项里带「不指定」的那个（项目下拉没有这一项，并发线程是数字）
    const envSel = dlg.locator("select").filter({ hasText: "不指定" }).first();
    ok("弹窗里有环境下拉", (await envSel.count()) === 1, `${await envSel.count()} 个`);

    const value = await envSel.inputValue();
    const label = await envSel.locator("option:checked").innerText();
    console.log(`  环境下拉：value=${JSON.stringify(value)} 显示「${label}」`);
    ok("① 默认不是「不指定」", value !== "", `value=${JSON.stringify(value)}`);
    ok("② 默认选中的是第一个环境（id 对得上）", value === String(envs[0].id), `${value} vs ${envs[0].id}`);
    ok("显示的名字也是它", label.trim() === envs[0].name, `${label.trim()} vs ${envs[0].name}`);

    let text = (await dlg.innerText()).replace(/\s+/g, " ");
    ok("默认态下不显示那句代价说明（默认已经是对的，没必要吓人）", !text.includes(HINT));
    await page.screenshot({ path: `${OUT}run_modal_env_default.png` });

    // ---------- ③ 手动改成「不指定」 ----------
    await envSel.selectOption("");
    await page.waitForTimeout(400);
    text = (await dlg.innerText()).replace(/\s+/g, " ");
    ok("③ 选「不指定」后出现代价说明", text.includes(HINT), text.slice(0, 240));
    await page.screenshot({ path: `${OUT}run_modal_env_none.png` });

    // ---------- ④ 改回来 ----------
    await envSel.selectOption(String(envs[0].id));
    await page.waitForTimeout(400);
    text = (await dlg.innerText()).replace(/\s+/g, " ");
    ok("④ 改回环境后说明消失", !text.includes(HINT), text.slice(0, 240));
    console.log(`  截图目录：${OUT}`);
  } finally {
    await browser.close();
  }

  console.log("\n" + "=".repeat(60));
  console.log(fail.length ? `${fail.length} 项失败：\n  - ${fail.join("\n  - ")}` : "全部通过");
  process.exit(fail.length ? 1 : 0);
})();
