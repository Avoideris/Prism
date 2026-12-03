/**
 * 右上角铃铛（站内通知收件箱）的浏览器取证。
 *
 * 为什么这些断言只能在浏览器里做：本仓 vitest 是 `environment: "node"`、没有 jsdom，
 * 纯函数之外的东西（角标数、未读/已读的视觉分档、深链跳转、弹层在窄屏的边界）
 * 全都落在这里。
 *
 * 最要紧的一条是 ⑤：**人已经在目标页时再点第二条通知**。`router.push` 只换 query
 * 不会重挂组件、也不发 popstate，所以纯 mount effect 收不到第二次跳转——`lib/deepLink.ts`
 * 那个自建订阅通道就是为这条存在的。删掉 emit()，只有这一条会挂，别的全绿。
 *
 * 前置**自己造，不靠库里剩什么**：未读不足就现跑一次真实执行（用例 id 向接口现问，
 * 不写死）。早先要求「库里已有两条未读执行通知」，可每轮修完都要开浏览器交付验收，
 * 人一点铃铛前置就没了——门禁于是红在"环境不对"上而不是"功能不对"上。
 * 角标那两条是双向断言：未读 >0 断数字、未读 =0 断红点消失（对照此前写死永远亮的行为）。
 *
 * ⑧「全部已读」同样自己造数：③ 会把仅有的未读清掉。这也顺带证了"跑完一次执行、
 * 刷一下铃铛里就有"。
 *
 * ⑨ 是**源被删掉之后**那一半：造一条 → 删掉它的执行记录 → 通知那一行还在（流水账，
 * 刻意不级联），但行尾要写明「执行记录已删除」、点下去不跳转只标已读。这一节里
 * 「删之前 source_deleted=false / 行尾没有提示」两条不是陪衬——少了它们，
 * `source_deleted` 恒为 true 的实现也能全绿。最后还要撞一次 **SQLite 的 id 复用**：
 * 重跑让新记录拿回刚删掉的那个 id，旧通知必须仍报已删除（只判"id 还在不在"的实现
 * 会在这里静默转绿，旧通知"点得开"、开出来的是别人）。
 *
 * 前置：前端 3066 + 后端 3088 都在跑，且项目 1 下至少有一个用例（造数就跑它）。
 * 用例**执行成功还是失败都不影响本门禁**：2026-08-24 起「成功/失败不同色」那条改成
 * 自己造样本了。此前它靠"库里刚好两种级别都有"，而本机项目 1 挂着一条会话级接口夹具、
 * 项目又没配环境（拼不出完整 URL），每次执行都停在夹具上 → 收件箱十条全是 failure，
 * 那条断言就永久红在一个不是功能问题的地方（收件箱封顶 10 条，成功的早被淘汰完了）。
 * 用法：node _verify_notify_bell.mjs
 */
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";
import { realToken, seedScript } from "./_auth.mjs";

const WEB = "http://localhost:3066";
const API = "http://127.0.0.1:3088/api/v1";
const OUT = new URL("./shots_notify/", import.meta.url).pathname.replace(/^\//, "");

const BELL = 'header [aria-label="通知"]';
// 弹层与配色下拉都是 data-surface="overlay"，靠铃铛按钮的父级把范围收窄
const POP = 'header div:has(> button[aria-label="通知"]) > [data-surface="overlay"]';
// 条目要按 data-notify-list 收窄：表头也有按钮（全部已读），
// 拿「弹层内所有 button」当行数会多数出一个来。
const ROWS = `${POP} [data-notify-list] > button`;
const READ_ALL = 'header [aria-label="全部已读"]';

const fail = [];
const ok = (label, cond, detail = "") => {
  console.log((cond ? "  [OK]   " : "  [FAIL] ") + label + (detail ? `  -> ${detail}` : ""));
  if (!cond) fail.push(label);
};

// 本轮 seedOneExecution 造过的执行记录 id，收尾由 cleanupSeeded() 删回去。
const SEEDED = [];

async function feed(token) {
  // limit 与前端 NOTIFY_KEY / 后端 RETENTION_PER_USER 一致（10）。这里若要多于前端的条数，
  // "DOM 行数 == 接口条数"那条断言就会在库里超过 10 条时假红。
  const res = await fetch(`${API}/notifications?limit=10`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  return (await res.json()).data;
}

/** 确保弹层是开着的。铃铛是 toggle，盲点会把开着的弹层关掉（早先版本就这么挂过）。 */
async function openBell(page) {
  if (await page.locator(POP).count()) return;
  await page.click(BELL);
  await page.waitForSelector(POP, { timeout: 5000 });
}

/**
 * 打开（或刷新）页面，并等到**铃铛的数据真的落地**。
 *
 * 不用 `waitUntil: "networkidle"`：本机 next dev 上它偶发等不到 500ms 静默窗口——
 * 实测 `/dashboard` 直接 30s 导航超时，而同一刻 curl 同一地址 0.1s 就 200。
 * 换成「domcontentloaded + 等 `/notifications` 那个响应落地」：后者才是角标断言
 * 真正依赖的信号。等的是**响应本身**、不是期望的数值，所以不构成"等到想要的数
 * 才断言"那种循环。
 */
async function land(page, url) {
  const landed = page.waitForResponse((r) => r.url().includes("/notifications?"), {
    timeout: 30000,
  });
  await (url
    ? page.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 })
    : page.reload({ waitUntil: "domcontentloaded", timeout: 60000 }));
  await landed.catch(() => {});
  await page.waitForSelector(BELL, { timeout: 20000 });
}

/** 角标文本；没有红点时返回 null。 */
const readBadge = (page) =>
  page.evaluate((sel) => {
    const s = document.querySelector(sel)?.querySelector("span");
    return s ? s.textContent.trim() : null;
  }, BELL);

/**
 * 第 idx 行行尾那枚「已删除」提示的文字；没有提示返回 null。
 *
 * **行本身不存在时返回 `"__NOROW__"` 而不是 null**：否则「删之前没有提示」那条断言
 * 在选错行 / 列表没渲染出来时也会绿，等于没写（本仓栽过：空列表上判空恒真）。
 */
const hintOf = (page, idx) =>
  page.evaluate(
    ([sel, i]) => {
      const row = document.querySelectorAll(sel)[i];
      if (!row) return "__NOROW__";
      const h = row.querySelector("[data-notify-dead-hint]");
      return h ? h.textContent.trim() : null;
    },
    [ROWS, idx]
  );

/** 等 DOM 行数追上接口条数：land() 只等响应落地，React 重渲染要再晚一拍。 */
const settleRows = (page, want) =>
  page
    .waitForFunction(
      ([sel, n]) => document.querySelectorAll(sel).length === n,
      [ROWS, want],
      { timeout: 10000 }
    )
    .catch(() => {});

/**
 * 跑一次真实执行，给收件箱留一条未读通知；返回 `{caseId, recordId}`（造不出来返 null）。
 *
 * ⑧ 需要「未读 > 0」，而 ③ 刚把仅有的那条清掉了。与其把前置抬回「≥2 条未读」
 * （人在浏览器里点几下就吃掉了），不如现场造一条。用例 id **向接口现问**，不写死
 * ——写死的 id 会在库里换数据那天变成假红。
 *
 * 回执行记录 id 是 ⑨ 要的：那一节得把这条记录删掉，再看通知怎么退化。
 *
 * 造的记录一律登记进 `SEEDED`，收尾时 `cleanupSeeded()` 删回去：造数落在**用户自己的
 * 项目 1** 里（本门禁必须用真项目——通知是按用户发的，跟项目无关，但用例得从项目 1 现问），
 * 不删就一轮攒 3~4 条「门禁造数-…」堆在「执行记录」页上。
 */
async function seedOneExecution(token, name = "门禁造数-全部已读") {
  const auth = { Authorization: `Bearer ${token}` };
  const listed = await (
    await fetch(`${API}/design/cases?project_id=1&page_size=1`, { headers: auth })
  ).json();
  // /design/cases 回**裸数组**，不套 {code,message,data} 信封；三种形状都兜一下
  const cases = Array.isArray(listed)
    ? listed
    : listed.items || listed.data?.items || listed.data || [];
  if (!cases.length) return null;
  const res = await fetch(`${API}/execution/run`, {
    method: "POST",
    headers: { ...auth, "Content-Type": "application/json" },
    body: JSON.stringify({ case_ids: [cases[0].id], name }),
  });
  if (!res.ok) return null;
  const body = await res.json();
  const recordId = body.data?.record_id ?? null;
  if (recordId !== null) SEEDED.push(recordId);
  return { caseId: cases[0].id, recordId };
}

/**
 * 把本轮造的执行记录删回去。
 *
 * ⑨ 已经手删过一条（那是它的被测行为），所以 404 要当成功——去重也去不掉这个：
 * SQLite 会**复用 id**，⑨ 的 "reborn" 记录拿的就是刚删掉那个号，同一个数字在
 * `SEEDED` 里出现两次是正常的。
 *
 * 通知那一半删不掉（收件箱只有 list / read / read-all，刻意没有 delete 端点），
 * 靠 RETENTION_PER_USER=10 滚动淘汰。所以这里只保证"记录不攒"，不声称"库里没痕迹"。
 */
async function cleanupSeeded(token) {
  if (!SEEDED.length) return;
  const auth = { Authorization: `Bearer ${token}` };
  const done = new Set();
  let gone = 0;
  for (const id of SEEDED) {
    if (done.has(id)) continue;
    done.add(id);
    const r = await fetch(`${API}/execution/records/${id}`, { method: "DELETE", headers: auth });
    if (r.ok || r.status === 404) gone++;
  }
  console.log(`\n清理本轮造的执行记录：${gone}/${done.size} 条（404 算已清）`);
  ok("门禁自己造的执行记录清干净了", gone === done.size, `${gone}/${done.size}`);
}

function assertBadge(actual, unread, when) {
  if (unread > 0) {
    ok(`${when}：角标显示未读数 ${unread}`, actual === String(unread), `DOM="${actual}"`);
  } else {
    ok(`${when}：未读 0 时红点消失（此前是写死永远亮）`, actual === null, `DOM="${actual}"`);
  }
}

(async () => {
  mkdirSync(OUT, { recursive: true });
  const token = await realToken();
  let before = await feed(token);
  // ③⑤ 要的是「点下去真会跳」的那种通知，所以**源已删的一律排掉**（`source_deleted`）：
  // 它们按设计只标已读、不跳转（见 ⑨），拿它们当前置会让 ③ 红在
  // "没跳转"上——而没跳转恰恰是对的。本机 dev 库里这种行一直有：`backend/scripts/e2e_*.py`
  // 那些取证脚本收尾时 `DELETE /projects/{id}`，项目级联把执行记录一并带走，
  // 通知却留着（流水账，刻意不级联）——⑨ 里说的第二条删除路径就是它。
  const slice = () => {
    const all = before.items.filter(
      (n) => n.category === "execution" && n.source_id !== null && !n.source_deleted
    );
    return { all, unread: all.filter((n) => n.read_at === null) };
  };
  let { all: execAll, unread: execUnread } = slice();
  console.log(`库里 ${before.items.length} 条，未读 ${before.unread} 条；执行类 ${execAll.length} 条（未读 ${execUnread.length}）`);

  // 前置不够就**现场造**，别红在"环境不对"上。未读被点空是常态：每轮修完都要开浏览器
  // 交付验收，人一点铃铛前置就没了（本轮就这么撞上一次）。既然 ⑧ 已经要造数，前置用同一招。
  for (let attempt = 0; attempt < 2 && (execUnread.length < 1 || execAll.length < 2); attempt++) {
    console.log(`  前置不足，现跑一次执行造数（第 ${attempt + 1} 次）…`);
    if (!(await seedOneExecution(token))) break;
    before = await feed(token);
    ({ all: execAll, unread: execUnread } = slice());
    console.log(`  造数后：执行类 ${execAll.length} 条（未读 ${execUnread.length}）`);
  }
  if (execUnread.length < 1 || execAll.length < 2) {
    console.log("\n造数也没凑够（要 ≥1 条未读执行通知 + ≥2 条执行通知）。检查项目 1 下有没有用例，");
    console.log("或在仓库根跑：F:/Prism/venv/Scripts/python.exe scripts/verify_notify_e2e.py");
    // 这条早退在造数**之后**：不清就把凑不够的那几条留在用户项目里了
    await cleanupSeeded(token);
    process.exit(1);
  }
  console.log("");

  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await ctx.addInitScript(seedScript({ token, theme: "light", material: "solid" }));
  const page = await ctx.newPage();

  // ---------- ① 角标读真实未读数 ----------
  console.log("== ① 角标 ==");
  await land(page, `${WEB}/dashboard`);
  assertBadge(await readBadge(page), before.unread, "首屏");

  // ---------- ② 弹层内容 ----------
  console.log("\n== ② 打开弹层 ==");
  await openBell(page);
  const rows = await page.$$(ROWS);
  ok(`条目数与接口一致（${before.items.length}）`, rows.length === before.items.length, `DOM ${rows.length} 行`);
  // 「最多保存显示十条」：库里也只留 10 条，所以这条同时管住了展示和保存两侧。
  // 直接数 DOM 而不是信接口回了几条——封顶要在人看到的那一层成立。
  ok("条目不超过 10 条", rows.length <= 10, `DOM ${rows.length} 行`);
  const headText = (await page.textContent(`${POP} > div:first-child`)).trim();
  if (before.unread > 0) {
    ok("表头写出未读条数", headText.includes(`${before.unread} 条未读`), headText);
  } else {
    ok("未读 0 时表头不写条数", !headText.includes("未读"), headText);
  }

  const visual = await page.evaluate((sel) => {
    return Array.from(document.querySelectorAll(sel)).map((b) => {
      const svg = b.querySelector("svg");
      const title = b.querySelector("span > span");
      return {
        iconColor: getComputedStyle(svg).color,
        borderLeft: getComputedStyle(b).borderLeftColor,
        titleWeight: getComputedStyle(title).fontWeight,
        text: (title.textContent || "").trim(),
      };
    });
  }, ROWS);
  ok("每条都取到了样式", visual.length === before.items.length, `${visual.length}/${before.items.length}`);

  // 成功/失败图标必须是两种颜色（"图标/颜色分明"这条要求就在这）
  const succColors = new Set(), failColors = new Set();
  before.items.forEach((n, i) => {
    if (!visual[i]) return;
    (n.level === "success" ? succColors : failColors).add(visual[i].iconColor);
  });
  ok("成功/失败图标各自同色", succColors.size <= 1 && failColors.size <= 1,
     `success=${[...succColors]} failure=${[...failColors]}`);
  // 「成功与失败不同色」不能等库里刚好两种级别都有：本机项目 1 挂着一条会话级接口夹具，
  // 项目又没配环境（拼不出完整 URL），于是每次执行都停在夹具上 → 收件箱十条全是 failure，
  // 这条断言就永久红在一个不是功能问题的地方。改成**拿真实信封造样本**：克隆库里的一行，
  // 只把 level 改成 success/failure 各一条，验的是渲染这一层（同 _verify_script_debug 的
  // 「跳过」那块面板）。克隆而不是手写字段，形状就跟真数据一致，不会漏字段漏出兜底分支。
  {
    const sample = JSON.parse(JSON.stringify(before.items[0]));
    const two = [
      { ...sample, id: 900001, level: "success", title: "样本-成功", read_at: null },
      { ...sample, id: 900002, level: "failure", title: "样本-失败", read_at: null },
    ];
    // 造响应开在**另一个标签页**上，不在主 page 上开：`page.unroute` 要拿同一个函数引用
    // 才摘得掉，传一个新写的箭头函数摘不掉（第一版就这么把造出来的两行留给了后面所有
    // 断言，角标、已读、深链一路全红——而产品一点问题都没有）。开新页就没有"摘不掉"这回事。
    const probe = await ctx.newPage();
    await probe.route(
      (url) => url.pathname === "/api/v1/notifications",
      (route) =>
        route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ code: 200, message: "ok", data: { items: two, unread: 2 } }),
        })
    );
    await land(probe, `${WEB}/dashboard`);
    await openBell(probe);
    const pair = await probe.evaluate((sel) =>
      Array.from(document.querySelectorAll(sel)).map((b) => ({
        color: getComputedStyle(b.querySelector("svg")).color,
        text: (b.querySelector("span > span")?.textContent || "").trim(),
      })), ROWS);
    console.log(`  造样本两行：${pair.map((x) => x.text + " " + x.color).join("  |  ")}`);
    ok("造样本渲染出两行", pair.length === 2, `DOM ${pair.length} 行`);
    const succ = pair.find((x) => x.text.includes("成功"))?.color ?? "";
    const failc = pair.find((x) => x.text.includes("失败"))?.color ?? "";
    ok("成功/失败图标各自取到颜色", !!succ && !!failc, `success=${succ} failure=${failc}`);
    ok("成功与失败不同色", !!succ && !!failc && succ !== failc, `${succ} vs ${failc}`);
    await probe.close();
    // 主 page 的弹层在造样本期间没被碰过，后面几节接着用
    await openBell(page);
  }

  // 未读 = 左侧强调竖条 + 加粗；已读 = 透明竖条
  const unreadIdx = before.items.map((n, i) => (n.read_at === null ? i : -1)).filter((i) => i >= 0);
  const readIdx = before.items.map((n, i) => (n.read_at !== null ? i : -1)).filter((i) => i >= 0);
  const transparent = (c) => c === "rgba(0, 0, 0, 0)" || c === "transparent";
  ok("未读行有强调竖条", unreadIdx.length > 0 && unreadIdx.every((i) => !transparent(visual[i].borderLeft)),
     unreadIdx.map((i) => visual[i].borderLeft).join(" | "));
  ok("已读行竖条透明", readIdx.every((i) => transparent(visual[i].borderLeft)),
     readIdx.length ? readIdx.map((i) => visual[i].borderLeft).join(" | ") : "（无已读行，空过）");
  if (unreadIdx.length && readIdx.length) {
    ok("未读标题比已读粗",
       Number(visual[unreadIdx[0]].titleWeight) > Number(visual[readIdx[0]].titleWeight),
       `未读 ${visual[unreadIdx[0]].titleWeight} vs 已读 ${visual[readIdx[0]].titleWeight}`);
  } else {
    console.log("  [skip] 未读/已读没同时存在，粗细对比这轮不测");
  }

  await page.screenshot({ path: `${OUT}bell_wide_open.png` });

  // ---------- ③ 点未读执行通知 → 落到执行记录并展开那次结果 ----------
  console.log("\n== ③ 深链：执行通知 → 执行记录弹窗 ==");
  const first = execUnread[0];
  await page.click(`${ROWS} >> nth=${before.items.indexOf(first)}`);
  await page.waitForURL(/\/execution\/records\?record=/, { timeout: 20000 });
  ok(`地址带上 ?record=${first.source_id}`, page.url().includes(`record=${first.source_id}`), page.url());
  const dlg = await page.waitForSelector('[role="dialog"][aria-label="执行结果"]', { timeout: 20000 }).catch(() => null);
  ok("执行结果弹窗自动展开", !!dlg);
  await page.screenshot({ path: `${OUT}deeplink_record_modal.png` });
  if (dlg) await page.click('[role="dialog"][aria-label="执行结果"] [aria-label="关闭"]');

  // ---------- ④ 那一条转已读、角标递减 ----------
  console.log("\n== ④ 点过就算已读 ==");
  const mid = await feed(token);
  const nowRead = mid.items.find((n) => n.id === first.id);
  ok(`#${first.id} 的 read_at 已写`, nowRead && nowRead.read_at !== null, String(nowRead?.read_at));
  ok("未读数递减 1", mid.unread === before.unread - 1, `${before.unread} -> ${mid.unread}`);
  assertBadge(await readBadge(page), mid.unread, "标已读后");

  // ---------- ⑤ 已在目标页时再点一条（deepLink 的 emit 通道） ----------
  console.log("\n== ⑤ 已在本页 → 再点一条仍要跳（emit 通道）==");
  ok("此刻确实已在执行记录页", page.url().includes("/execution/records"), page.url());
  // 已读的也行：这条测的是跳转通道，与读未读无关。源已删的不行（那种按设计不跳）。
  const second = mid.items.find(
    (n) =>
      n.category === "execution" &&
      n.source_id !== null &&
      !n.source_deleted &&
      n.source_id !== first.source_id
  );
  // 前置只保证「≥2 条源还活着的执行通知」，不保证它们指着两条**不同**的记录；
  // 挑不出第二条时报红收场，别让脚本崩在 nth=-1 上（崩了就看不出是环境还是功能）。
  ok("挑得出第二条指向别的记录的执行通知", !!second,
     `执行类共 ${mid.items.filter((n) => n.category === "execution").length} 条`);
  if (!second) {
    await browser.close();
    console.log("\n" + "=".repeat(60));
    console.log(`${fail.length} 项失败：\n  - ${fail.join("\n  - ")}`);
    process.exit(1);
  }
  await openBell(page);
  await page.click(`${ROWS} >> nth=${mid.items.indexOf(second)}`);
  await page
    .waitForFunction((id) => location.search.includes(`record=${id}`), second.source_id, { timeout: 20000 })
    .catch(() => {});
  ok(`地址换成 ?record=${second.source_id}`, page.url().includes(`record=${second.source_id}`), page.url());
  const dlg2 = await page.waitForSelector('[role="dialog"][aria-label="执行结果"]', { timeout: 20000 }).catch(() => null);
  ok("同页第二次点击也展开了弹窗（没有 emit 的话只有这条会挂）", !!dlg2);
  if (dlg2) await page.click('[role="dialog"][aria-label="执行结果"] [aria-label="关闭"]');

  // ---------- ⑥ AI 通知 → 对话页那个会话 ----------
  console.log("\n== ⑥ 深链：AI 通知 → 对话页 ==");
  const cur = await feed(token);
  const ai = cur.items.find(
    (n) => n.category === "ai_chat" && n.source_id !== null && !n.source_deleted
  );
  if (!ai) {
    console.log("  [skip] 库里没有 AI 通知");
  } else {
    await openBell(page);
    await page.click(`${ROWS} >> nth=${cur.items.indexOf(ai)}`);
    await page.waitForURL(/\/ai\/chat\?session=/, { timeout: 25000 });
    ok(`地址带上 ?session=${ai.source_id}`, page.url().includes(`session=${ai.source_id}`), page.url());
    await page.waitForTimeout(2000);
    ok("对话页没白屏", (await page.locator("main").innerText()).trim().length > 0);
    await page.screenshot({ path: `${OUT}deeplink_ai_session.png` });
  }

  // ---------- ⑦ 刷新后角标与库一致 ----------
  console.log("\n== ⑦ 刷新后角标仍与库一致 ==");
  const end = await feed(token);
  await land(page);
  assertBadge(await readBadge(page), end.unread, "刷新后");

  // ---------- ⑧ 全部已读 ----------
  console.log("\n== ⑧ 全部已读 ==");
  const seeded = await seedOneExecution(token);
  if (!seeded) {
    console.log("  [skip] 造数没成（项目 1 下一个用例都没有？），全部已读这轮测不了");
    fail.push("⑧ 造数失败，全部已读未取证");
  } else {
    // 铃铛是 20 秒一轮，等不起；直接刷页面拿最新的一份。
    // **必须回到一个干净的页面**，不能 reload 当前地址：此刻地址栏里可能还挂着
    // ③/⑤ 留下的 `?record=N`，一刷新深链就自动把「执行结果」弹窗开起来，它那层
    // `inset-0` 背板会把铃铛弹层里的点击全吃掉（Playwright 报
    // "subtree intercepts pointer events"，重试到超时）。⑥ 被 [skip] 时更容易撞上
    // ——本轮把保留上限降到 10 条后 AI 通知常被执行通知挤出窗口，⑥ 就是常态跳过。
    await land(page, `${WEB}/dashboard`);
    const seededFeed = await feed(token);
    ok(`造数后确有未读（跑了用例 #${seeded.caseId}）`, seededFeed.unread > 0, `unread=${seededFeed.unread}`);
    assertBadge(await readBadge(page), seededFeed.unread, "造数后");

    await openBell(page);
    ok("未读 > 0 时表头有「全部已读」", (await page.locator(READ_ALL).count()) === 1);
    await page.screenshot({ path: `${OUT}bell_before_read_all.png` });
    await page.click(READ_ALL);
    // 未读归零后整段表头右侧不再渲染，按钮自己消失——拿它当完成信号，别拿 timeout 等
    await page
      .waitForSelector(READ_ALL, { state: "detached", timeout: 15000 })
      .catch(() => {});

    const cleared = await feed(token);
    ok("库里未读清零", cleared.unread === 0, `unread=${cleared.unread}`);
    ok(
      "每一条的 read_at 都真写上了（不是只把角标藏了）",
      cleared.items.every((n) => n.read_at !== null),
      `仍为空：${cleared.items.filter((n) => n.read_at === null).length} 条`
    );
    assertBadge(await readBadge(page), 0, "全部已读后");
    ok("未读为 0 时按钮不再渲染", (await page.locator(READ_ALL).count()) === 0);
    // 点它是为了清红点、不是关窗口：弹层必须还开着，否则人看不到"变灰"这个回执
    ok("弹层没被这次点击关掉", (await page.locator(POP).count()) === 1);
    // 行上挂着 transition-colors（150ms），读早了会抓到竖条**褪色的中间态**
    // ——实测 rgba(36,99,235,0.545)，而字重其实已经回到 400，也就是说 React 早就
    // 重渲染完了，红的只是 CSS 还在过渡。等它落定再断言；真有一行没转已读时，
    // 这里会等到超时、下面那条照样红，所以不是把断言放宽。
    await page
      .waitForFunction(
        (sel) =>
          Array.from(document.querySelectorAll(sel)).every((b) => {
            const c = getComputedStyle(b).borderLeftColor;
            return c === "rgba(0, 0, 0, 0)" || c === "transparent";
          }),
        ROWS,
        { timeout: 3000 }
      )
      .catch(() => {});
    const afterStyles = await page.evaluate(
      (sel) =>
        Array.from(document.querySelectorAll(sel)).map((b) => ({
          borderLeft: getComputedStyle(b).borderLeftColor,
          weight: getComputedStyle(b.querySelector("span > span")).fontWeight,
          text: (b.querySelector("span > span").textContent || "").trim(),
        })),
      ROWS
    );
    const clear = (c) => c === "rgba(0, 0, 0, 0)" || c === "transparent";
    const stillUnread = afterStyles.filter(
      (s) => !clear(s.borderLeft) || Number(s.weight) >= 500
    );
    ok(
      "所有行当场变成已读样式（竖条透明 + 不再加粗）",
      afterStyles.length > 0 && stillUnread.length === 0,
      `${afterStyles.length} 行；仍显未读：${
        stillUnread.map((s) => `"${s.text}"(${s.borderLeft} ${s.weight})`).join(" / ") || "无"
      }`
    );
    await page.screenshot({ path: `${OUT}bell_after_read_all.png` });

    // 幂等：再点一次不该炸（此刻按钮已消失，直接打接口）
    const again = await fetch(`${API}/notifications/read-all`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}` },
    });
    const body = await again.json();
    ok("已经全读了再调一次返 0 而不是报错", again.ok && body.data?.updated === 0,
       `HTTP ${again.status} updated=${body.data?.updated}`);
  }

  // ---------- ⑨ 源被删掉的通知：只标已读、不跳转 ----------
  console.log("\n== ⑨ 源已删除 ==");
  const staged = await seedOneExecution(token, "门禁造数-源将被删");
  if (!staged || staged.recordId === null) {
    console.log("  [skip] 造数没成（项目 1 下一个用例都没有？）");
    fail.push("⑨ 造数失败，源已删除未取证");
  } else {
    const recId = staged.recordId;
    const auth = { Authorization: `Bearer ${token}` };
    const idxOf = (fd, srcId) =>
      fd.items.findIndex((n) => n.category === "execution" && n.source_id === srcId);

    // **先钉"活的"再钉"死的"**：只断删除后那一半的话，`source_deleted` 恒为 true
    // 的实现也能全绿——那就等于没测。
    const born = await feed(token);
    const aliveIdx = idxOf(born, recId);
    ok(`新记录 #${recId} 的通知进了列表`, aliveIdx >= 0, `feed 共 ${born.items.length} 条`);
    ok("删之前 source_deleted=false", born.items[aliveIdx]?.source_deleted === false,
       `source_deleted=${born.items[aliveIdx]?.source_deleted}`);
    await land(page, `${WEB}/dashboard`);
    await openBell(page);
    await settleRows(page, born.items.length);
    const hintAlive = await hintOf(page, aliveIdx);
    ok("删之前行尾没有「已删除」", hintAlive === null, `hint=${hintAlive}`);

    // 删掉源。通知**刻意不跟着删**（`models/notification.py`：站内通知是流水账而非投影），
    // 所以那一行还在，只是点下去无处可跳。
    const del = await fetch(`${API}/execution/records/${recId}`, { method: "DELETE", headers: auth });
    ok(`删掉执行记录 #${recId}`, del.ok, `HTTP ${del.status}`);
    const gone = await fetch(`${API}/execution/records/${recId}`, { headers: auth });
    ok("记录真没了（再取回 404）", gone.status === 404, `HTTP ${gone.status}`);

    const dead = await feed(token);
    const deadIdx = idxOf(dead, recId);
    ok("通知没被一起清掉", deadIdx >= 0, `feed 共 ${dead.items.length} 条`);
    const deadRow = dead.items[deadIdx];
    ok("删之后 source_deleted 翻成 true", deadRow?.source_deleted === true,
       `source_deleted=${deadRow?.source_deleted}`);
    // 后端刻意**不**把 source_id 抹成 null：「从来没有源」和「源被删了」得能分开，
    // 否则无源通知也会被标成「已删除」，那是假话。
    ok("source_id 原样留着", deadRow?.source_id === recId, `source_id=${deadRow?.source_id}`);

    await land(page, `${WEB}/dashboard`);
    await openBell(page);
    await settleRows(page, dead.items.length);
    const hintDead = await hintOf(page, deadIdx);
    ok("行尾写明「执行记录已删除」", hintDead === "执行记录已删除", `hint=${hintDead}`);
    await page.screenshot({ path: `${OUT}bell_dead_source.png` });

    // 点它。**这一条就是用户报的那个症状**：以前会跳到一个 404 的 record 上，页面静默
    // 什么都不发生。现在不跳、弹层刻意留着（关了又不跳才叫"点了没反应"）、已读照旧写。
    const urlBefore = page.url();
    await page.click(`${ROWS} >> nth=${deadIdx}`);
    // 给 router.push 留出"真会发生的话早就发生了"的时间窗；③ 的跳转 20s 内必到，
    // 而这里是要证**没有**跳转，只能靠等一拍再看。
    await page.waitForTimeout(1500);
    ok("地址没动（没往 404 的 record 上跳）", page.url() === urlBefore, page.url());
    ok("地址里没有 ?record=", !page.url().includes("record="), page.url());
    ok("弹层刻意留着", (await page.locator(POP).count()) === 1);
    const clicked = await feed(token);
    const clickedRow = clicked.items.find((n) => n.id === deadRow.id);
    ok("点了仍算已读", clickedRow?.read_at !== null, `read_at=${clickedRow?.read_at}`);

    // SQLite 把删掉的最大 id 让给下一次插入：重跑一次，新记录很可能又拿到 recId。
    // 只判「这个 id 还在不在」的实现会在这里静默转绿——旧通知"点得开"，开出来的是别人。
    const reborn = await seedOneExecution(token, "门禁造数-id 复用");
    if (!reborn || reborn.recordId === null) {
      fail.push("⑨ id 复用一节造数失败");
    } else if (reborn.recordId !== recId) {
      console.log(`  [skip] 新记录拿到 #${reborn.recordId}、没复用 #${recId}，这次撞不上 id 复用`);
    } else {
      const reused = await feed(token);
      const oldRow = reused.items.find((n) => n.id === deadRow.id);
      const sameSrc = reused.items.filter(
        (n) => n.category === "execution" && n.source_id === recId
      );
      const newRow = sameSrc.reduce((a, b) => (b.id > a.id ? b : a), sameSrc[0]);
      ok(`新记录复用了 #${recId}，同一 source_id 上现在有两条通知`,
         !!oldRow && !!newRow && newRow.id !== oldRow.id,
         `旧 #${oldRow?.id} 新 #${newRow?.id}`);
      // 判据是 created_at：源一定先于它的通知诞生，所以"源比通知新"只可能是 id 被复用了
      ok("旧通知仍报已删除（不认那条借了 id 的新记录）", oldRow?.source_deleted === true,
         `source_deleted=${oldRow?.source_deleted}`);
      ok("复用后的新通知是活的", newRow?.source_deleted === false,
         `source_deleted=${newRow?.source_deleted}`);
    }
  }

  // ---------- ⑩ 390px：右对齐弹层最坏姿态 ----------
  console.log("\n== ⑩ 390px 窄屏弹层 ==");
  const narrow = await browser.newContext({ viewport: { width: 390, height: 844 } });
  await narrow.addInitScript(seedScript({ token, theme: "light", material: "solid" }));
  const np = await narrow.newPage();
  await land(np, `${WEB}/dashboard`);
  await openBell(np);
  const geo = await np.evaluate((sel) => {
    const r = document.querySelector(sel).getBoundingClientRect();
    return { left: r.left, right: r.right, width: r.width, vw: window.innerWidth };
  }, POP);
  ok("弹层没被切出左边界", geo.left >= 0, `left=${geo.left.toFixed(1)}`);
  ok("弹层没溢出右边界", geo.right <= geo.vw + 0.5, `right=${geo.right.toFixed(1)} vw=${geo.vw}`);
  // 左缘要落在页面内边距上（16px，px-4）。只断 ">= 0" 太松：贴着 0 也算过，
  // 而真正想要的是"和页面其它内容一样对齐"。留 2px 容差给 calc 的取整。
  ok("左缘对齐页面内边距 16px", Math.abs(geo.left - 16) <= 2, `left=${geo.left.toFixed(1)}`);
  // 宽度是 calc 算出来的，顺手证一下 Tailwind 真把 calc 编译进去了（下划线写法）。
  // 这个 108 是 NotificationBell 里 6.75rem 的复写：16(左内边距) + 68(用户菜单，sm 以下
  // 藏了名字所以是定值) + 8(gap-2) + 16(右内边距)。顶栏右簇的内边距一变两处都要改
  // ——上面那条「左缘 16px」会先炸，别只改这一处把它按绿（§5.38 就是这么被抓出来的：
  // 用户菜单从 pr-2 收成 pr-3 胶囊，左缘悄悄挪到 12px）。
  ok("宽度按 100vw-6.75rem 生效", Math.abs(geo.width - (geo.vw - 108)) <= 2,
     `width=${geo.width.toFixed(1)} 期望=${geo.vw - 108}`);
  await np.screenshot({ path: `${OUT}bell_narrow_open.png` });
  console.log(`  截图目录：${OUT}`);

  await browser.close();
  await cleanupSeeded(token);
  console.log("\n" + "=".repeat(60));
  console.log(fail.length ? `${fail.length} 项失败：\n  - ${fail.join("\n  - ")}` : "全部通过");
  process.exit(fail.length ? 1 : 0);
})();
