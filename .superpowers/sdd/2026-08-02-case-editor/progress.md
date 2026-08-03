# SDD ledger — plan: docs/superpowers/plans/2026-08-02-case-editor.md
# 注意：项目非 git 仓库，用文件快照 + diff -u 代替 git diff；无提交，用快照范围标识变更

Task 1: complete (api_runner.py + test_api_runner.py, review clean, 13/13 pytest 复跑确认)
Task 2: complete (testdesign.py +GET /cases/{id}, review clean, 路由注册已实测确认)
Task 3: complete (case-editor/types.ts, review clean, type-check EXIT=0 — .next 缓存噪音忽略)
Task 4: complete (case-editor/CodeEditor.tsx, review clean, build 编译通过且无 window-SSR 错误)
Task 5: complete (lib/hooks.ts TestCaseItem 扩展 + useCase/updateCase, review clean, type-check EXIT=0)
Task 6: complete (RequestTab/AssertionsTab/ExtractorsTab, review clean, type-check EXIT=0, 无 slate)
Task 7: complete (PreconditionTab/UiStepsTab, review clean, 解包层级与防竞速已核)
Task 8: build 复核 — rm -rf .next 后 npm run build EXIT=0，/design/cases/[id] 作为动态路由产出 9.39 kB。
         早前的 pages-manifest.json ENOENT 确认为 .next 陈旧缓存产物，非代码缺陷。
