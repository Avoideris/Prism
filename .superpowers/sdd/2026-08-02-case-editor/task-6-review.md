# Task 6 Review：请求 / 断言 / 提取器 三个页签

## SPEC: ✅

## 质量: Approved

逐条核对 8 点全局约束：

1. **三组件均为受控组件** ✅
   - `RequestTab` props `{ value: RequestPayload; onChange }`；`AssertionsTab` props `{ value: Assertion[]; onChange }`；`ExtractorsTab` props `{ value: Extractor[]; onChange }`。三文件均无 `useState`，内部 `update/remove/add` 全部走 `onChange` 上抛。签名与 brief 第 11-13 行逐字一致。

2. **`RequestTab` headers/params 用 `KeyValueEditor`，`add()` 防重复空行，body 用 `CodeEditor language="json"`** ✅
   - `KeyValueEditor`（行 9-80）含 key 输入 + value 输入 + 删除按钮三列；`add()` 行 37 `if ("" in value) return` 防重入；body 行 103-108 `<CodeEditor ... language="json" height="240px">`。完全符合 brief。
   - **重点核 `updateKey`**（行 20-24）：用 `for (const [k, v] of entries) next[k === oldKey ? newKey : k] = v` 重建对象——`Object.entries` 保序、改键时其它行原样保留、空键 `""` 经 `add()` 注入后作为新行占位。逻辑正确，符合 brief 行 136 的设计意图。

3. **`AssertionsTab` 7 种类型下拉 + `meta?.needsExpr` 显隐 + `expected` 统一字符串上抛** ✅
   - `ASSERTION_TYPES`（types.ts 行 86-94）共 7 项：status_code / contains / jsonpath / gt / lt / regex / rt_lt，下拉逐项渲染。
   - 行 42 `const meta = ASSERTION_TYPES.find((t) => t.value === a.type)`，行 57 `{meta?.needsExpr && (<Input .../>}` 三处（select/value/className 三处消费 meta）显隐正确。jsonpath/gt/lt 显示 expr，其余隐藏。
   - expected：行 69 `value={String(a.expected ?? "")}`、行 70 `onChange={(e) => update(i, { expected: e.target.value })}`——读时 `String()` 转字符串显示、写时字符串原样上抛。`Assertion.expected` 在 types.ts 行 33 是 `string | number` 联合，赋字符串合法。符合 brief 行 234 取舍说明（Task 8 转回 number）。
   - **重点核 type 切换残留 expr**：行 48 `onChange={(e) => update(i, { type: e.target.value })}` 仅 patch `type`，不触碰 `expr`。brief 行 234 既定不清空，未擅自加清空逻辑——符合预期，不作为缺陷。

4. **`ExtractorsTab` 两列 + `${名称}` 模板字符串嵌套转义** ✅
   - 行 41-54 两列：`name`（w-56）+ `expr`（flex-1 font-mono）+ 删除。
   - 行 30 `<code className="font-mono">${"{名称}"}</code>` —— `${` 起模板、`"{名称}"` 是字符串字面量、`}` 闭模板，渲染结果为 `${名称}`，转义正确。

5. **用设计 token，无 `slate-*`** ✅
   - 三文件 `grep slate-` 各 0 匹配。
   - 使用的 token 全部在 `tailwind.config.ts` 定义：`text-foreground`/`text-muted-foreground`/`text-faint-foreground`（行 34-36 `faint.foreground`）/`text-destructive`/`border-border`/`bg-card`；字号 `text-small`/`text-body`（行 65-72 fontSize 层级）。`text-faint-foreground` 在 `@/components/ui` 自身 Input/SearchInput 已用，属既定 token。

6. **复用 `@/components/ui` 与 `./CodeEditor` 与 `./types`** ✅
   - `@/components/ui/index.tsx` 已导出 `Button`/`Input`/`Select`/`EmptyState`：Button 行 47、Input 行 253、Select 行 283、EmptyState 行 236。三者签名与用法匹配（AssertionsTab 的 `EmptyState title="暂无断言"`、ExtractorsTab `title="暂无提取器"` 仅用 title prop，符合定义）。
   - `./CodeEditor` 行 20-30 导出 `CodeEditor`，props `{ value; onChange; language?; height? }`，RequestTab 传 `value/onChange/language="json"/height="240px"` 全部匹配。
   - `./types` 行 32-59 导出 `Assertion`/`Extractor`/`RequestPayload`，行 86 `ASSERTION_TYPES` 常量导出。`AssertionsTab` 行 5 `import { ASSERTION_TYPES, type Assertion } from "./types"` 正确。

7. **`npm run type-check` EXIT=0** ✅（独立复核）
   - 本审查者亲自执行 `cd "F:/new_ai/frontend" && npm run type-check`，输出 `> tsc --noEmit` 后无任何错误行，`EXIT=0`。非信任执行者报告。

8. **无多余改动、不加依赖、不碰别的文件** ✅
   - 仅创建三个新文件，未修改 `types.ts`/`CodeEditor.tsx`/`hooks.ts`。无新依赖引入（`lucide-react`/`next/dynamic` 均既存）。

## 发现（Critical > Important > Minor）

- 无 Critical。
- 无 Important。
- Minor（非阻断，仅记录）：
  - `AssertionsTab`/`ExtractorsTab` 的"添加"按钮用 `variant="default"`（描边次按钮），`RequestTab` 的"添加"按钮用 `variant="ghost"`。两页签间按钮风格略不一致，但两者均逐字照 brief，且 brief 未规定统一，故不计为缺陷。
  - 三文件列表行均用 `key={i}`（数组 index 作 key）。删行时若频繁插删会有 React reconciliation 代价，但受控数组无稳定 id 可用，brief 自身亦如此写，可接受。
  - `KeyValueEditor` 的 `updateKey` 改键时若 `newKey` 与已有某行 key 撞名会静默覆盖（后行写前行）。brief 未要求处理，且实际撞名场景少，不计缺陷。

## ⚠️ Cannot verify from diff

- 无。本次跑通了真实 `type-check`（EXIT=0 已亲自验证），不依赖执行者报告。其余约束（受控性、token、复用、转义）均可从源码静态确证。

## 结论

可进入下一任务（Task 7）。三文件与 brief 逐字一致，类型检查通过，无遗留问题。
