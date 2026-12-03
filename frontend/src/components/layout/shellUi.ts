/**
 * 外壳（顶栏 / 侧栏）共用的几件形状（§5.38：跟门面页 `/login` 同一套语言）。
 *
 * 顶栏那三颗图标钮 + 铃铛长得一样、三个弹层也长得一样，却分在两个文件里 ——
 * 各写一份的话改一处漏一处（本仓已经在「保存数 / 展示数」上栽过同一种）。
 * 放在这里而不是 `Topbar.tsx` 里导出：`Topbar` 反过来 import `NotificationBell`，
 * 从它身上取常量会成环。
 *
 * 颜色一律走 token（`bg-muted` / `bg-popover` / `border-border`），
 * 门面那些写死的色号（`#EDEDED` 等）不搬进来 —— 外壳要跟着 8 套配色走。
 */

/** 顶栏图标钮：圆胶囊 + 中性 hover 淡底。就是门面导航右边那颗圆钮的位置。 */
export const ICON_BTN =
  "shrink-0 rounded-full p-2 text-muted-foreground transition-colors duration-200 hover:bg-muted hover:text-foreground";

/**
 * 顶栏弹层的外框。宽度由各自补（配色 w-56 / 用户 w-52 / 通知走窄屏算式）。
 *
 * `rounded-xl` = 16px = `--radius-xl` 浮层档，对应门面登录盒的 `rounded-2xl` 邻档；
 * `_verify_p0.mjs` 的 overlay 段要求浮层圆角 ≥ 16，这一档正好压线之上。
 */
export const OVERLAY_PANEL =
  "absolute right-0 top-full z-50 mt-2 overflow-hidden rounded-xl border border-border bg-popover";
