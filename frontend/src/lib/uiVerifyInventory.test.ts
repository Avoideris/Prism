/**
 * §1.11 门禁脚本入库完整性。
 *
 * 这一条挂账的原文是「`frontend/scripts/ui-verify/` 47 个 `.mjs` 仅 13 个进 git，
 * 未跟踪文件无 git 兜底」。侦察后发现三件事：
 *
 *   ① 原描述已过期 —— `package.json` 挂的 21 支 `ui:verify:*` 早已全部入库
 *      （commit 2f57947「ui-verify 浏览器取证脚本 35 个」那次就收口了）；
 *   ② 真正的缺口是**新脚本不进 git**：`_shoot_artifact_preview.mjs` /
 *      `_shoot_kb_rag.mjs` / `_shoot_kb_search.mjs` 三支未跟踪；
 *   ③ 连带查出 README 的别名表**自称是全集实际只有 10/21**，且列了 3 个已被删的文件。
 *
 * 取证脚本是这个仓的**验收证据载体**（每个需求条目的真机验收都靠复跑它们），
 * 丢了不是少一个文件，是少一份可复现的证据。所以这里把「入库」钉成三件事：
 * 别名不许断链、README 必须列全且不许列幽灵、目录里每支 `.mjs` 都要被 git 跟踪。
 *
 * 这些断言全是静态的（读 `package.json` / `README.md` / 目录 + 问一次 git），
 * 不需要起前端也不需要浏览器 —— 与 `_verify_*.mjs` 那层真环境门禁分工不同。
 */
import { describe, it, expect } from "vitest";
import { execFileSync } from "node:child_process";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { resolve } from "node:path";

/** `frontend/`（本文件在 `src/lib/`） */
const ROOT = resolve(__dirname, "../..");
const UI_VERIFY_REL = "scripts/ui-verify";
const UI_VERIFY = resolve(ROOT, UI_VERIFY_REL);

const pkg = JSON.parse(readFileSync(resolve(ROOT, "package.json"), "utf-8")) as {
  scripts: Record<string, string>;
};
const readme = readFileSync(resolve(UI_VERIFY, "README.md"), "utf-8");

/** 本目录的门禁别名：`ui:verify` / `ui:verify:*` / `ui:shots` / `ui:shots:*` */
const GATE_ALIAS_RE = /^ui:(verify|shots)(:[a-z0-9-]+)?$/;
/** 别名命令里真正被 `node` 执行的脚本 */
const NODE_TARGET_RE = /\bnode\s+(\S+\.mjs)\b/g;
/** 别名命令里 `npm run <别名>` 形式的链式引用 */
const CHAIN_RE = /\bnpm run (ui:[a-z0-9-:]+)/g;

const gateAliases = Object.keys(pkg.scripts).filter((k) => GATE_ALIAS_RE.test(k));

function nodeTargets(cmd: string): string[] {
  return [...cmd.matchAll(NODE_TARGET_RE)].map((m) => m[1]);
}

function chainedAliases(cmd: string): string[] {
  return [...cmd.matchAll(CHAIN_RE)].map((m) => m[1]);
}

describe("§1.11 ui-verify 脚本入库完整性", () => {
  // 没有这条兜底，下面几条在正则写错时会「零命中 → 零失败」地全绿。
  it("别名清单不能为空（防判据自身失效后静默全绿）", () => {
    expect(gateAliases.length, "从 package.json 里一支门禁别名都没抠出来").toBeGreaterThanOrEqual(20);
    expect(nodeTargets(pkg.scripts["ui:verify:p0"] ?? "")).toEqual([
      `${UI_VERIFY_REL}/_verify_p0.mjs`,
    ]);
  });

  it("每个门禁别名指向的脚本都真的在盘上（别名断链）", () => {
    const missing: string[] = [];
    for (const alias of gateAliases) {
      for (const target of nodeTargets(pkg.scripts[alias])) {
        if (!existsSync(resolve(ROOT, target))) missing.push(`${alias} → ${target}`);
      }
    }
    expect(missing, "脚本被删/改名后忘了同步 package.json，别名会指向不存在的文件").toEqual([]);
  });

  it("每个别名都必须真的在跑一个脚本（不许留空壳别名）", () => {
    const empty = gateAliases.filter(
      (a) => a !== "ui:verify" && nodeTargets(pkg.scripts[a]).length === 0,
    );
    expect(empty, "别名存在但命令里没有 `node *.mjs`，等于挂了个不做事的门禁").toEqual([]);
  });

  it("`ui:verify` 链上引用的别名都真的存在", () => {
    const known = new Set(Object.keys(pkg.scripts));
    const chain = chainedAliases(pkg.scripts["ui:verify"] ?? "");
    expect(chain.length, "`ui:verify` 整链一支别名都没解析出来").toBeGreaterThanOrEqual(6);
    expect(chain.filter((a) => !known.has(a))).toEqual([]);
  });

  it("README 的别名表必须列全（别名存在但没人知道怎么用 = 半个入库）", () => {
    // 不能用裸 `includes`：`ui:verify:nativeX` 里**包含** `ui:verify:native`，
    // 光看子串会把「打错一个字母」判成「写了」——变异验证正是这么抓出这条判据的。
    // 后向断言排除字母/数字/连字符；`:` 不排除（`ui:verify` 后面本来就跟着 `:`）。
    const mentioned = (a: string) =>
      new RegExp(`${a.replace(/:/g, "\\:")}(?![A-Za-z0-9-])`).test(readme);
    const undocumented = gateAliases.filter((a) => !mentioned(a));
    expect(undocumented, "新增别名后要同步 scripts/ui-verify/README.md").toEqual([]);
  });

  // 反向：这条正是本轮抓出「README 列了 `_shoot_full.mjs` / `_shoot_p1.mjs` /
  // `_analyze.mjs` 三个已被删文件」的那条。文档列幽灵比漏列更坏 —— 照着跑会 404。
  it("README 里点名的每个脚本都真的存在（不许列幽灵）", () => {
    const named = [...new Set([...readme.matchAll(/`(_[A-Za-z0-9_]+\.mjs)`/g)].map((m) => m[1]))];
    expect(named.length, "README 里一个脚本名都没解析出来").toBeGreaterThanOrEqual(20);
    expect(named.filter((n) => !existsSync(resolve(UI_VERIFY, n)))).toEqual([]);
  });

  // 直接钉住原缺陷：`git ls-files` 不认 = 没有 git 兜底 = 下次清理就被当垃圾扫掉。
  it.skipIf(!existsSync(resolve(ROOT, ".git")) && !existsSync(resolve(ROOT, "../.git")))(
    "目录里每支 `.mjs` 都已被 git 跟踪", () => {
      const onDisk = readdirSync(UI_VERIFY)
        .filter((f) => f.endsWith(".mjs"))
        .sort();
      expect(onDisk.length).toBeGreaterThanOrEqual(50);

      // 一次问全目录，别按文件 spawn —— 51 次 git 要 18 秒，一次只要 0.2 秒。
      const listed = execFileSync("git", ["-C", ROOT, "ls-files", UI_VERIFY_REL], {
        encoding: "utf-8",
      })
        .split("\n")
        .map((s) => s.trim())
        .filter((p) => p.endsWith(".mjs"));
      const tracked = new Set(listed.map((p) => p.slice(p.lastIndexOf("/") + 1)));
      expect(tracked.size, "git ls-files 一支都没列出来（当前不在 git 仓库里？）").toBeGreaterThanOrEqual(
        50,
      );

      expect(
        onDisk.filter((n) => !tracked.has(n)),
        "新加的取证脚本要 `git add`，否则它只是本机的一份临时文件",
      ).toEqual([]);
    },
  );
});
