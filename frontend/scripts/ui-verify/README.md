# UI 验收脚本（§6 基线 UI-18 / 分期 P0/P1/P2 取证）

对应需求基线 `docs/需求文档_整理.md` §6（macOS 磨砂玻璃简白）的截图矩阵与降级/性能实测。
**从 `frontend/` 目录运行**（脚本内截图输出路径为 `./shots_glass`，相对本目录）。

| 脚本 | 用途 | 对应验收项 |
|------|------|-----------|
| `_shoot_full.mjs` | 全页截图基线（UI-18 模板来源） | UI-18 |
| `_shoot_glass.mjs` | 6 代表页 × 明暗 × glass/solid = 24 张 + 正交性验证 | UI-18、UI-15 |
| `_shoot_p1.mjs` | P1 批次补拍（Popover/Tooltip/滚动条/状态药丸等） | UI-10、UI-18 |
| `_verify_p0.mjs` | P0 批次断言（默认主题、首屏无闪色、玻璃排除清单） | UI-01/02/03/07 |
| `_verify_p1.mjs` | P1 批次断言 | UI-10/12 |
| `_verify_contrast.mjs` | 对比度截图取样实测（50 样本，明暗 × 3 页，产 `ui12-contrast.json`） | UI-12 |
| `_check_glass_p2.mjs` | P2 实测：磨砂元素计数、深色玻璃、三通道降级、长表格 fps | UI-11/13/16 |
| `_analyze.mjs` | 截图分析辅助 | — |

截图产物写入 `shots_glass/`（已 gitignore，不入库）。

> 运行前提：前端 dev server 在 3066、后端在 3088。
> `_verify_contrast.mjs` 会用 `admin/admin123` 真登录换 token（可用 `ATP_USER` / `ATP_PWD` 覆盖）——
> 后端在跑时假 token 会被 401 拦截器踢到 `/login`，页面跳走就测不成。

```bash
npm run ui:verify           # 依次执行 P0/P1/P2 + 对比度验收
npm run ui:verify:p0        # 只执行指定阶段
npm run ui:verify:contrast  # 只跑 UI-12 对比度取样
npm run ui:shots            # 生成玻璃主题截图矩阵
```
