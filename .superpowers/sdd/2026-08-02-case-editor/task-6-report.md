# Task 6 报告：请求 / 断言 / 提取器 三个页签

## 产出文件
- `frontend/src/components/case-editor/RequestTab.tsx`
- `frontend/src/components/case-editor/AssertionsTab.tsx`
- `frontend/src/components/case-editor/ExtractorsTab.tsx`

三者均为受控组件，props 严格遵循 brief：`value` / `onChange` 上抛，不持自身状态。

## Step 4：类型检查

```
> api-automation-platform-frontend@0.1.0 type-check
> tsc --noEmit

EXIT=0
```

退出码 `EXIT=0`，无任何错误输出（既存 `.next/types/...page.ts not found` 噪音本次未出现，即便出现也按约定忽略，看真实退出码即可）。

## 自评逐条

| # | 检查项 | 结果 |
|---|--------|------|
| 1 | 三个文件按 brief 逐字抄写，未私自加清空 expr 逻辑、未改 props 签名 | ✅ |
| 2 | `RequestTab`：`KeyValueEditor` 内部函数，`add()` 有 `if ("" in value) return` 防重复空行；`updateKey` 用 `Object.entries` 重建以保留顺序 | ✅ |
| 3 | `RequestTab`：body 用 `CodeEditor` + `language="json"` + `height="240px"` | ✅ |
| 4 | `AssertionsTab`：`meta?.needsExpr` 三处用 `ASSERTION_TYPES.find()`；type 切换后 expr 残留旧值（brief 既定行为，未加清空） | ✅ |
| 5 | `AssertionsTab`：`expected` 统一以字符串上抛（`String(a.expected ?? "")` 显示、`e.target.value` 回写） | ✅ |
| 6 | `ExtractorsTab`：两列行编辑（name + expr），`${名称}` 说明用 `<code className="font-mono">${"{名称}"}</code>` 正确转义模板字符串嵌套 | ✅ |
| 7 | 样式用设计 token（`text-foreground` / `text-muted-foreground` / `text-faint-foreground` / `border-border`（隐含于 ui 控件）/ `bg-card`（隐含）/ `text-destructive` / `text-small` / `text-body`） | ✅ |
| 8 | 无 `slate-*`（`grep slate-` 三个文件无匹配） | ✅ |
| 9 | 复用 `@/components/ui` 的 `Button`/`Input`/`Select`/`EmptyState`，`CodeEditor` 从 `./CodeEditor`，类型与 `ASSERTION_TYPES` 从 `./types` | ✅ |
| 10 | 未触碰 `types.ts` / `CodeEditor.tsx` / `hooks.ts` | ✅ |

## 偏差

无。三个文件与 brief 逐字一致，类型检查通过。

## Step 5：提交

非 git 仓库（`F:\new_ai` 无 `.git`），按 brief 跳过。
