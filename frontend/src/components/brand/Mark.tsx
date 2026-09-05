/**
 * 品牌标记。单路径 SVG，取色一律走 `currentColor`。
 *
 * 原来内联在 `app/login/page.tsx` 里，§5.38 把外壳（侧栏品牌头）也换成同一个标记之后
 * 抽到这里 —— 门面与侧栏是同一个产品，标记不该有两份各自会漂的副本。
 *
 * **颜色留在调用点，这里一个色号都不写。** 门面是一块写死色号的固定板
 * （`text-[#545454] dark:text-[#bebebe]`，深色档必须跟着变，写死 rgb(84,84,84) 在
 * `#1c1c1e` 胶囊上只剩 1.6:1 等于看不见）；而侧栏的颜色必须跟着 8 套配色走
 * （`text-[hsl(var(--shell-fg))]`）。把任一边的色号收进组件，另一边就跟着错。
 */
export function Mark({ className, size = 18 }: { className?: string; size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 256 256"
      fill="none"
      aria-hidden
      className={className}
    >
      <path
        fill="currentColor"
        d="M 160 88 L 194 34 L 216 0 L 256 0 L 256 40 L 221.5 93.5 L 200 128 L 256 128 L 256 256 L 96 256 L 96 168 L 64.246 220 L 40 256 L 0 256 L 0 216 L 34 162 L 56 128 L 0 128 L 0 0 L 160 0 Z"
      />
    </svg>
  );
}
