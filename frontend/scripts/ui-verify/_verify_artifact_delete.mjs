/**
 * Skills 产物库「删除」确认框的浏览器取证（2026-08-20 用户报障：
 * 「Skills 产物库点击删除，需要一个提示，是否需要把源文件一起删除」）。
 *
 * 为什么必须在浏览器里做：这条需求的全部内容就是**人在界面上被问到了什么**，
 * 以及点了哪个按钮之后磁盘上到底发生了什么。后端单测锁的是端点行为
 * （`tests/test_artifact_delete.py`），这里锁的是"问没问"和"两条路各走通"。
 *
 * 三个分支各自取证：
 *   ③ 仅删除记录  → 记录消失、**磁盘源文件还在**（脚本直接 stat 磁盘，不信接口的话）
 *   ④ 同时删除源文件 → 记录和文件一起消失
 *   ⑤ 源文件早就不在 → 确认框改口，不摆那个假选择
 * 外加一条负向断言：**不许退回原生 `confirm()`** —— 那玩意只有两个格子，
 * 装不下这次要问的选择。挂 `page.on("dialog")`，一旦弹原生框就红。
 *
 * 造数自己造（三个产物现上传），删完把自己留下的孤儿文件清掉：门禁不许给人的产物库留垃圾，
 * 也不许碰人本来就有的产物。
 *
 * 前置：前端 3066 + 后端 3088 都在跑。
 * 用法：node _verify_artifact_delete.mjs
 */
import { chromium } from "playwright-core";
import { existsSync, mkdirSync, readdirSync, unlinkSync } from "node:fs";
import { join } from "node:path";
import { realToken, seedScript } from "./_auth.mjs";

const WEB = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";
// 上传落盘的位置：settings.UPLOAD_DIR("./uploads") 相对**后端进程的 cwd**（F:\Prism\backend）
const ARTIFACT_DIR = "F:/Prism/backend/uploads/artifacts";
const OUT = new URL("./shots_artifact/", import.meta.url).pathname.replace(/^\//, "");

const DIALOG = '[role="dialog"][aria-label="删除产物"]';
const NOTICE = "[data-artifact-notice]";

const fail = [];
const ok = (label, cond, detail = "") => {
  console.log((cond ? "  [OK]   " : "  [FAIL] ") + label + (detail ? `  -> ${detail}` : ""));
  if (!cond) fail.push(label);
};

/** 现场造一个产物：上传一个内容确定的小文件，返回 {id, filename, path}。 */
async function seedArtifact(token, tag) {
  const filename = `gate_${tag}_${Date.now().toString(36)}.txt`;
  const form = new FormData();
  form.append("file", new Blob([`门禁造数 ${tag}`], { type: "text/plain" }), filename);
  const res = await fetch(`${API}/skills/artifacts/upload`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
    body: form,
  });
  if (!res.ok) throw new Error(`上传产物失败：HTTP ${res.status}`);
  const id = (await res.json()).data?.id;
  // 落盘名是 art_<随机>_<原名>：按原名后缀反查，别去猜那 8 位随机数
  const onDisk = readdirSync(ARTIFACT_DIR).filter((f) => f.endsWith(`_${filename}`));
  if (onDisk.length !== 1) throw new Error(`磁盘上找不到刚上传的文件：${filename}`);
  return { id, filename, path: join(ARTIFACT_DIR, onDisk[0]) };
}

async function listArtifacts(token) {
  const res = await fetch(`${API}/skills/artifacts`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  return (await res.json()).data ?? [];
}

/** 打开产物库页并等到列表数据落地（不用 networkidle，本机 next dev 上它偶发等不到静默窗口）。 */
async function landList(page) {
  const landed = page.waitForResponse((r) => r.url().includes("/skills/artifacts"), {
    timeout: 30000,
  });
  await page.goto(`${WEB}/ai/skills-artifacts`, {
    waitUntil: "domcontentloaded",
    timeout: 60000,
  });
  await landed.catch(() => {});
  await page.waitForSelector("table", { timeout: 20000 });
}

const rowOf = (page, filename) => page.locator("tbody tr", { hasText: filename });

/** 点某一行的删除图标，等确认框出来。 */
async function openDeleteDialog(page, filename) {
  await rowOf(page, filename).locator('button[title="删除"]').click();
  await page.waitForSelector(DIALOG, { timeout: 10000 });
}

(async () => {
  mkdirSync(OUT, { recursive: true });
  if (!existsSync(ARTIFACT_DIR)) {
    console.log(`产物目录不存在：${ARTIFACT_DIR}（后端至少要上传过一次产物）`);
    process.exit(1);
  }
  const token = await realToken();

  const keep = await seedArtifact(token, "keep");
  const purge = await seedArtifact(token, "purge");
  const lost = await seedArtifact(token, "lost");
  // ⑤ 的前置：把磁盘上的源文件抽掉，只留库里的记录（模拟被手工清理过的老产物）
  unlinkSync(lost.path);
  console.log(`造数：${keep.filename} / ${purge.filename} / ${lost.filename}（最后一个已抽掉源文件）\n`);

  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await ctx.addInitScript(seedScript({ token, theme: "light", material: "solid" }));
  const page = await ctx.newPage();

  // 负向断言：原生 confirm/alert 一律算红。confirm 只有确定/取消两格，
  // 装不下「记录 vs 源文件」这个选择，退回它就等于这次需求没做。
  const nativeDialogs = [];
  page.on("dialog", async (d) => {
    nativeDialogs.push(`${d.type()}: ${d.message()}`);
    await d.dismiss().catch(() => {});
  });

  await landList(page);

  // ---------- ① 点删除先问，且问的是"源文件一起删吗" ----------
  console.log("== ① 确认框问到了源文件 ==");
  await openDeleteDialog(page, keep.filename);
  const text = (await page.textContent(DIALOG)).replace(/\s+/g, "");
  ok("弹出的是应用内确认框（不是原生 confirm）", nativeDialogs.length === 0,
     nativeDialogs.join(" | ") || "无原生弹窗");
  ok("确认框写出了产物名", text.includes(keep.filename), text.slice(0, 80));
  ok("确认框问到「源文件」", text.includes("源文件"), text.slice(0, 120));
  ok("两条路各有一个按钮", (await page.locator(`${DIALOG} button:text-is("仅删除记录")`).count()) === 1 &&
     (await page.locator(`${DIALOG} button:text-is("同时删除源文件")`).count()) === 1);
  await page.screenshot({ path: `${OUT}dialog_both_options.png` });

  // ---------- ② 取消什么都不做 ----------
  console.log("\n== ② 取消 ==");
  await page.click(`${DIALOG} button:text-is("取消")`);
  await page.waitForSelector(DIALOG, { state: "detached", timeout: 5000 }).catch(() => {});
  ok("确认框关掉了", (await page.locator(DIALOG).count()) === 0);
  ok("记录还在（取消没顺手删）", (await listArtifacts(token)).some((a) => a.id === keep.id));
  ok("源文件还在", existsSync(keep.path));

  // ---------- ③ 仅删除记录：文件必须留在磁盘上 ----------
  console.log("\n== ③ 仅删除记录 ==");
  await openDeleteDialog(page, keep.filename);
  await page.click(`${DIALOG} button:text-is("仅删除记录")`);
  await page.waitForSelector(DIALOG, { state: "detached", timeout: 15000 }).catch(() => {});
  const keepNotice = await page.textContent(NOTICE).catch(() => "");
  ok("回执说清了源文件被保留", /保留/.test(keepNotice || ""), keepNotice);
  ok("列表里那一行没了", (await rowOf(page, keep.filename).count()) === 0);
  ok("库里的记录删掉了", !(await listArtifacts(token)).some((a) => a.id === keep.id));
  // 这条是本次需求的核心：说了只删记录，磁盘上的文件就必须还在
  ok("磁盘源文件仍在", existsSync(keep.path), keep.path);
  await page.screenshot({ path: `${OUT}notice_record_only.png` });

  // ---------- ④ 同时删除源文件：两份一起没 ----------
  console.log("\n== ④ 同时删除源文件 ==");
  await openDeleteDialog(page, purge.filename);
  await page.screenshot({ path: `${OUT}dialog_before_purge.png` });
  await page.click(`${DIALOG} button:text-is("同时删除源文件")`);
  await page.waitForSelector(DIALOG, { state: "detached", timeout: 15000 }).catch(() => {});
  const purgeNotice = await page.textContent(NOTICE).catch(() => "");
  ok("回执写明记录与源文件都删了", /源文件/.test(purgeNotice || "") && !/保留/.test(purgeNotice || ""), purgeNotice);
  ok("库里的记录删掉了", !(await listArtifacts(token)).some((a) => a.id === purge.id));
  ok("磁盘源文件也没了", !existsSync(purge.path), purge.path);

  // ---------- ⑤ 源文件早就不在：不摆那个假选择 ----------
  console.log("\n== ⑤ 源文件已丢失 ==");
  await landList(page); // 重新取一遍 file_exists
  await openDeleteDialog(page, lost.filename);
  const lostText = (await page.textContent(DIALOG)).replace(/\s+/g, "");
  ok("说明改口成「找不到源文件」", lostText.includes("找不到"), lostText.slice(0, 120));
  ok("不再提供「同时删除源文件」", (await page.locator(`${DIALOG} button:text-is("同时删除源文件")`).count()) === 0);
  ok("只留一个「删除记录」", (await page.locator(`${DIALOG} button:text-is("删除记录")`).count()) === 1);
  await page.screenshot({ path: `${OUT}dialog_file_missing.png` });
  await page.click(`${DIALOG} button:text-is("删除记录")`);
  await page.waitForSelector(DIALOG, { state: "detached", timeout: 15000 }).catch(() => {});
  const lostNotice = await page.textContent(NOTICE).catch(() => "");
  ok("回执说明源文件此前就不在", /不在/.test(lostNotice || ""), lostNotice);
  ok("记录删掉了", !(await listArtifacts(token)).some((a) => a.id === lost.id));

  ok("整轮没出现过原生弹窗", nativeDialogs.length === 0, nativeDialogs.join(" | ") || "无");
  console.log(`  截图目录：${OUT}`);
  await browser.close();

  // 清理：③ 刻意留在磁盘上的那份是门禁自己造的垃圾，测完自己收走
  if (existsSync(keep.path)) unlinkSync(keep.path);

  console.log("\n" + "=".repeat(60));
  console.log(fail.length ? `${fail.length} 项失败：\n  - ${fail.join("\n  - ")}` : "全部通过");
  process.exit(fail.length ? 1 : 0);
})();
