"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Loader2, Moon, Sun, X } from "lucide-react";
import { useAuth } from "@/lib/auth";
import { apiErrorMessage } from "@/lib/api";
import { useTheme } from "@/lib/useTheme";
import { Mark } from "@/components/brand/Mark";
import {
  BADGE,
  CTA_LABEL,
  FORM_HINT,
  FORM_TITLE,
  HEADLINE,
  NAV,
  STACK,
  STACK_HEADING,
  SUBTEXT,
} from "@/components/landing/content";

/**
 * 门面页 / 登录页 —— Liquid Glass hero：白底 + 左上蓝色光晕 + 玻璃导航 + 右侧玻璃球视频。
 *
 * ## 这一版换掉了什么
 * 上一版是全屏背景视频 + 左下角 320px hero（机械手白棚视频）。这一版参照 Taskly 的
 * "Liquid Glass" hero：白底、左上角两层模糊蓝色光晕（#60B1FF / #319AFF）、玻璃导航
 * 胶囊（backdrop-blur + 内高光）、右侧一颗 glassy orb 视频球（mix-blend-screen 滤掉黑底，
 * hue-rotate(-55deg) saturate(250%) brightness(1.2) contrast(1.1) 把紫色素材调成品牌蓝）。
 *
 * ## 三条约束，改这页之前先读（沿用上一版，一字未松）
 *
 * 1. **这页跟明暗、不跟配色与材质**。全站 8 套配色 × 明暗 × solid/glass，门面只吃明暗：
 *    浅色档白底 + 浅蓝光晕 + 深蓝文字，深色档 `#101011` 底 + 压暗光晕 + 浅蓝文字。
 *    颜色全是写死的字面量（不读 `--background` 之类的 token），换配色或材质必须画出
 *    **完全相同**的一帧 —— `_verify_landing.mjs` ⑤ 钉着。明暗走全站同一个开关
 *    （`useTheme().setMode` → `localStorage.theme` + `html.dark`），渲染一律用 `dark:`
 *    变体而不读 React 状态（防闪脚本在首帧前就加好 `.dark`，读状态必闪）。
 *
 * 2. **文案与数字一律来自 `components/landing/content.ts`**，不许直接写在 JSX 里。
 *    参照稿的 "Rated 4.9/5 by 2700+ customers" 与 "Trusted by …" 厂商 logo 墙都是
 *    社会证明 —— 平台没有可列的客户与评分，写上去就是编假话（本仓栽过一次，见
 *    content.ts 头注）。徽标条沿用真实的两个数字（功能页数 / 内置函数条数），
 *    底部换成平台自己真跑在其上的技术栈（STACK，每条都有仓库出处）。
 *
 * 3. **orb 视频是同源素材**（`public/landing/orb.webm` + 首帧 poster），随仓库发布。
 *    原始出处是 future.co 的 orb-purple.webm（紫色玻璃球，500×500），已下载本地化 —
 *    外链 CDN 在这台机器上浏览器直连恒 `ERR_CONNECTION_CLOSED`（上一版报障
 *    「首页 3d 怎么没有了」的根因），门禁 ⑨ 断外网钉死这条。
 *    `prefers-reduced-motion` 下视频**暂停并回到第一帧**（门禁 ④ 两帧逐字节相同）。
 *
 * ## 与参照稿差的色号（门禁算过账，别"改回去"）
 * 参照稿 CTA 是 rgba(0,132,255,0.8) + 白字 —— 压白底只有 **3.68:1**，低于本仓门禁
 * 阈值 4.5（`_verify_contrast.mjs`）。填充态用 **bg-blue-600 + 白字 5.17:1**，
 * 悬停 bg-blue-700 **6.70:1**；玻璃感由 inset 内高光承担，不从底色里抠。
 * 其余色号沿用上一版算账结果：标题 gray-900/gray-50、副文案 gray-600/gray-400、
 * 徽标条 blue-700/blue-400（浅色档 blue-600 只剩 0.03 余量，11.5px 小字余量该更宽）。
 * 每个数由 `_verify_landing.mjs` ②③ 从真实渲染像素上明暗各量一遍钉住。
 */

/** orb 视频与首帧 poster：同源、随仓库发布（见文件头约束 3）。 */
const VIDEO_SRC = "/landing/orb.webm";
const VIDEO_POSTER = "/landing/orb-poster.jpg";

/**
 * orb 的校色：把紫色素材转成品牌蓝（参照稿原值，别调）。
 * mix-blend-screen 让黑底在白底上消失；深色档下黑底透出 `#101011`，球体照常发光。
 */
const ORB_FILTER = "hue-rotate(-55deg) saturate(250%) brightness(1.2) contrast(1.1)";

/**
 * 玻璃材质（导航胶囊 / 标记 / 明暗开关）：backdrop-blur-[50px] + 30% 白 + 内高光。
 * 刻意**不**用在登录盒子上 —— 盒子必须是不透明实色（门禁 ⑥：盒内不许出现 backdrop-filter，
 * 表单可读性不许赌背后的视频帧）。
 */
const GLASS =
  "border border-black/10 bg-white/30 backdrop-blur-[50px] shadow-[inset_0px_4px_4px_0px_rgba(255,255,255,0.25)] dark:border-white/10 dark:bg-white/10";

/** 输入框：一个边框色号同时满足两档的 3:1（WCAG 1.4.11）。 */
const FIELD =
  "w-full rounded-lg border border-gray-500 bg-white px-3.5 py-2.5 text-[13px] text-gray-900 outline-none transition-colors focus:border-blue-600 focus:ring-1 focus:ring-blue-600 dark:bg-[#111113] dark:text-gray-100 dark:focus:border-blue-400 dark:focus:ring-blue-400";

/** 必填校验失败的红边：往 FIELD 上追加，边框/焦点圈换成错误红。 */
function cnField(base: string, hasError: string | undefined): string {
  const err =
    "border-red-500 focus:border-red-500 focus:ring-red-500 dark:border-red-500 dark:focus:border-red-500";
  return hasError ? `${base} ${err}` : base;
}

/**
 * 品牌标记的取色。标记本身在 `components/brand/Mark.tsx`（单路径 SVG，currentColor），
 * 这一页是写死色号的固定板；侧栏那个要跟 8 套配色，所以色号留在调用点（§5.38）。
 */
const LOGO_COLOR = "text-[#545454] dark:text-[#bebebe]";

/** Fustat（Bold）→ Inter → 系统字体。Fustat 只有拉丁字形，中文按预期落回系统字体。 */
const BRAND_FONT = { fontFamily: "var(--font-fustat), var(--font-inter), system-ui, sans-serif" };

/** 尾随箭头。父级 `group` 悬停时右移 2px——多处复用，别各写一份。 */
function Arrow() {
  return (
    <span aria-hidden className="inline-block transition-transform duration-200 group-hover:translate-x-0.5">
      →
    </span>
  );
}

/** 盒子内可聚焦元素的选择器，Tab 环用。 */
const FOCUSABLE = 'button:not([disabled]), input:not([disabled]), a[href]';

export default function LoginPage() {
  const router = useRouter();
  const { login, token, ready, hydrate } = useAuth();
  const { setMode } = useTheme();

  // 不预填凭据：本页对未认证访问者公开，预填等于把账号密码摆在门口
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  // 必填项逐字段提示：提交时才显示，输入即清除（与下方 error 横幅分工——
  // error 是服务端返回的业务错误，fieldErrors 是本地必填校验）。
  const [fieldErrors, setFieldErrors] = useState<{ username?: string; password?: string }>({});

  /** 登录盒子是否打开。关着时 hero 只有 CTA，参照稿的静止版式保持原样。 */
  const [boxOpen, setBoxOpen] = useState(false);
  /**
   * 登录后要去的落点。
   * `(main)` 的会话守卫把未登录访问弹回本页时**不带 `?next=`**（见那边的
   * `router.replace("/login")`），所以导航链接不真的跳走——就地记下落点，登录后再 push。
   */
  const [next, setNext] = useState<string | null>(null);

  const videoRef = useRef<HTMLVideoElement>(null);
  const userRef = useRef<HTMLInputElement>(null);
  const ctaRef = useRef<HTMLButtonElement>(null);
  const boxRef = useRef<HTMLDivElement>(null);

  // 本页独立于 (main) 布局，需要自己触发会话恢复，否则 ready 永远为 false
  useEffect(() => {
    hydrate();
  }, [hydrate]);

  useEffect(() => {
    if (ready && token) router.replace("/dashboard");
  }, [ready, token, router]);

  /**
   * 减少动态效果：暂停视频并回到第一帧。
   *
   * **必须挂 `play` 事件，不能只在挂载时 pause 一次**——这是个竞态：`autoPlay` 是等
   * 缓冲够了才真正起播的，比 effect 晚。只 pause 一次的话，pause 落在"还没起播"的
   * 视频上（无效），随后浏览器照样把它播起来。
   *
   * **依赖数组必须带 `ready`**：`ready` 为 false 时组件走早退分支，没渲染 `<video>`，
   * effect 依赖写 `[]` 就再也不会跑（门禁抓出来过）。
   */
  useEffect(() => {
    const v = videoRef.current;
    if (!v) return;
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");

    // 写成箭头 const 而不是 `function`：函数声明提升会让 TS 把 `v` 退回 `| null`（TS18047）
    const halt = () => {
      v.pause();
      // readyState<1 时 currentTime 赋值不生效，等元数据到了再定一次
      if (v.readyState >= 1) v.currentTime = 0;
      else v.addEventListener("loadedmetadata", () => { v.currentTime = 0; }, { once: true });
    };
    const apply = () => {
      if (mq.matches) halt();
      else {
        void v.play().catch(() => {
          // 浏览器仍可能拒绝自动播放（省电模式等）；背景静止不影响任何功能
        });
      }
    };
    /** 起播的那一刻再按一次——竞态就靠这条兜住。 */
    const onPlay = () => {
      if (mq.matches) halt();
    };

    apply();
    v.addEventListener("play", onPlay);
    mq.addEventListener("change", apply); // 系统设置可以在页面开着的时候改
    return () => {
      v.removeEventListener("play", onPlay);
      mq.removeEventListener("change", apply);
    };
  }, [ready]);

  /** 打开登录盒子。CTA、徽标条、导航链接都走这里；焦点由下面的 effect 接管。 */
  const openBox = useCallback((target: string | null) => {
    setNext(target);
    setBoxOpen(true);
  }, []);

  /** 关掉盒子；焦点归还同样交给 effect。 */
  const closeBox = useCallback(() => {
    setBoxOpen(false);
    setError("");
  }, []);

  /**
   * 盒子的焦点管理：开 → 落到用户名框；关 → 还给 CTA（键盘用户不该在 Esc 之后掉回 body）。
   * **必须走 effect 不能用 requestAnimationFrame**：rAF 回调发生在浏览器画下一帧之前，
   * 而门禁在 waitForSelector 看到盒子的同一拍就量 activeElement —— rAF 那一拍还没轮到，
   * 焦点检查就成了抛硬币（红过一次）。effect 在 React 提交 DOM 后同步刷新，等盒子
   * 能被选中的那一刻，焦点请求已经发过了。
   */
  const wasOpen = useRef(false);
  useEffect(() => {
    if (boxOpen) userRef.current?.focus();
    else if (wasOpen.current) ctaRef.current?.focus();
    wasOpen.current = boxOpen;
  }, [boxOpen]);

  /** 模态键盘行为：Esc 关闭 + Tab 在盒子里成环。 */
  const onBoxKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") {
      e.preventDefault();
      closeBox();
      return;
    }
    if (e.key !== "Tab") return;
    const items = [...(boxRef.current?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? [])];
    if (!items.length) return;
    const first = items[0];
    const last = items[items.length - 1];
    if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    } else if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last.focus();
    }
  };

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    // 必填校验前置：缺哪项就在哪个字段下方出红字，不让请求白跑一趟
    const errs: { username?: string; password?: string } = {};
    if (!username.trim()) errs.username = "请输入用户名";
    if (!password.trim()) errs.password = "请输入密码";
    setFieldErrors(errs);
    if (Object.keys(errs).length > 0) return;
    setError("");
    setLoading(true);
    try {
      await login(username, password);
      router.push(next ?? "/dashboard");
    } catch (err: unknown) {
      // 拦截器 reject 的是后端响应体（对象），用 apiErrorMessage 把后端原文端到用户眼前
      setError(apiErrorMessage(err, "登录失败"));
    } finally {
      setLoading(false);
    }
  }

  // 会话恢复期间给一块同底色的空板：别先闪一下门面再跳走
  if (!ready) {
    return <div className="min-h-screen bg-white dark:bg-[#101011]" />;
  }

  return (
    <div
      data-landing
      className="relative min-h-screen overflow-hidden bg-white dark:bg-[#101011] [-webkit-font-smoothing:antialiased]"
    >
      {/* ——— 背景层：左上两层模糊蓝色光晕（浅色档亮、深色档压暗） ———
          两档各一层、用 opacity 交叉淡入，而不是在 style 里按状态选渐变：
          `dark:` 变体走 CSS，首帧就是对的（读 React 状态会先亮一下再变暗）。
          光晕集中在顶部、远离 hero 文字区——字块底下的有效亮度仍接近纯底色（门禁 ③ 逐帧量）。 */}
      <div data-landing-scrim aria-hidden className="absolute inset-0 z-[1] overflow-hidden">
        <div className="absolute inset-0 transition-opacity duration-300 dark:opacity-0">
          <div
            className="absolute -left-56 -top-64 h-[600px] w-[600px] rounded-full opacity-45 blur-[110px]"
            style={{ background: "#60B1FF" }}
          />
          <div
            className="absolute -top-40 left-[10%] h-[420px] w-[420px] rounded-full opacity-35 blur-[130px]"
            style={{ background: "#319AFF" }}
          />
        </div>
        <div className="absolute inset-0 opacity-0 transition-opacity duration-300 dark:opacity-100">
          {/* 深色档光晕压到 10%：窄屏下徽标条落在光晕半径内，20%/15% 实测只有 4.25:1（门禁 ⑦）；
              再亮一度就把小字压出 4.5 了，深色氛围感让位给可读性。 */}
          <div
            className="absolute -left-56 -top-64 h-[600px] w-[600px] rounded-full opacity-10 blur-[110px]"
            style={{ background: "#60B1FF" }}
          />
          <div
            className="absolute -top-40 left-[10%] h-[420px] w-[420px] rounded-full opacity-10 blur-[130px]"
            style={{ background: "#319AFF" }}
          />
        </div>
      </div>

      <div className="relative z-10 mx-auto flex min-h-screen w-full max-w-[1600px] flex-col">
        {/* ============ 导航：玻璃胶囊（标记+字标 / 链接+CTA / 明暗开关） ============
            三段式是有门禁的：`_verify_shell_landing.mjs` ④ 量 `nav > div:nth-child(2)`
            的圆角必须 16px（rounded-xl）、标记胶囊与侧栏圆钮同档（rounded-full）、
            链接过渡必须 200ms —— 别把三段并成一条。 */}
        <nav
          data-landing-nav
          className="flex items-center justify-center gap-2 px-4 pt-[30px] sm:gap-3 sm:px-8"
        >
          <div
            data-landing-mark
            className={`flex h-10 shrink-0 items-center gap-2 rounded-full px-3.5 sm:h-11 ${GLASS}`}
            title="ATP 自动化测试平台"
          >
            <Mark className={LOGO_COLOR} />
            <span
              style={BRAND_FONT}
              className="text-[15px] font-bold tracking-tight text-[#545454] dark:text-[#bebebe]"
            >
              Prism
            </span>
          </div>

          <div className={`flex items-center gap-4 rounded-xl px-4 py-2.5 sm:gap-8 sm:px-7 sm:py-3 ${GLASS}`}>
            {NAV.map((item) => (
              <a
                key={item.path}
                href={item.path}
                // 未登录点进去会被守卫弹回来，所以就地唤起盒子、把落点记下
                onClick={(e) => {
                  e.preventDefault();
                  openBox(item.path);
                }}
                className="text-[12px] font-medium text-gray-700 transition-colors duration-200 hover:text-gray-900 dark:text-gray-300 dark:hover:text-white sm:text-[14px]"
              >
                {item.title}
              </a>
            ))}
            {/* 导航条里的玻璃 CTA（参照稿的 SignUp 位）。窄屏藏掉：390 宽下四条链接已经占满胶囊。
                是 <button> 不是 <a>：门禁 ① 钉死导航里恰好四条 <a>。 */}
            <button
              type="button"
              onClick={() => openBox(null)}
              className="group ml-1 hidden items-center gap-1.5 rounded-xl bg-blue-600 px-3.5 py-1.5 text-[12px] font-medium text-white shadow-[inset_0px_4px_4px_0px_rgba(255,255,255,0.35)] transition-all duration-200 hover:bg-blue-700 sm:inline-flex"
            >
              {CTA_LABEL}
              <Arrow />
            </button>
          </div>

          {/* 明暗开关：全站同一个（写 localStorage.theme + html.dark），登录后继续生效。
              图标画的是**点下去会变成的那一档**，两个图标都渲染、由 CSS 决定谁露脸。 */}
          <button
            type="button"
            data-landing-theme-toggle
            aria-label="切换明暗外观"
            onClick={() =>
              setMode(document.documentElement.classList.contains("dark") ? "light" : "dark")
            }
            className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-full text-[#545454] transition-colors hover:text-gray-900 dark:text-[#bebebe] dark:hover:text-white sm:h-11 sm:w-11 ${GLASS}`}
          >
            <Moon className="h-[18px] w-[18px] dark:hidden" aria-hidden />
            <Sun className="hidden h-[18px] w-[18px] dark:block" aria-hidden />
          </button>
        </nav>

        {/* ============ hero：左文右球（窄屏上单列，球在文下） ============ */}
        <div className="grid flex-1 items-center gap-6 px-6 py-6 sm:px-10 lg:grid-cols-2 lg:gap-10">
          <div data-landing-hero className="max-w-xl">
            <a
              href="/dashboard"
              data-landing-badge
              onClick={(e) => {
                e.preventDefault();
                openBox(null);
              }}
              className="group mb-6 inline-flex items-center gap-2 rounded-full border border-black/10 bg-white/40 px-4 py-1.5 text-[12.5px] font-medium text-blue-700 backdrop-blur-[20px] transition-colors duration-200 hover:text-blue-800 dark:border-white/15 dark:bg-white/5 dark:text-blue-400 dark:hover:text-blue-300"
            >
              {BADGE}
              <Arrow />
            </a>

            <h1
              data-landing-headline
              style={BRAND_FONT}
              className="mb-5 text-[2.25rem] font-bold leading-[1.05] tracking-[-0.02em] text-gray-900 dark:text-gray-50 sm:text-[3.25rem] lg:text-[4.5rem]"
            >
              {HEADLINE}
            </h1>

            <p
              data-landing-subtext
              className="mb-8 max-w-md text-[16px] font-normal leading-[1.6] tracking-[-0.01em] text-gray-600 dark:text-gray-400 sm:text-[18px]"
            >
              {SUBTEXT}
            </p>

            {/* 主 CTA：bg-blue-600 + 白字 5.17:1（参照稿 rgba(0,132,255,0.8) 只有 3.68:1，见文件头）。
                玻璃感靠 inset 内高光；hover 放大 1.02 是参照稿原样。 */}
            <button
              ref={ctaRef}
              type="button"
              data-landing-cta
              onClick={() => openBox(null)}
              className="group inline-flex items-center gap-3 rounded-xl bg-blue-600 px-7 py-3.5 text-[15px] font-medium text-white shadow-[inset_0px_4px_4px_0px_rgba(255,255,255,0.35)] backdrop-blur-[2px] transition-all duration-200 hover:scale-[1.02] hover:bg-blue-700"
            >
              {CTA_LABEL}
              <span
                aria-hidden
                className="flex h-5 w-5 items-center justify-center rounded-full bg-white/25 text-[12px] transition-transform duration-200 group-hover:translate-x-0.5"
              >
                →
              </span>
            </button>
          </div>

          {/* 玻璃球：mix-blend-screen 滤掉黑底 + 校色成品牌蓝。窄屏排在文案下方、收小。
              aria-hidden：纯装饰，读屏不该念它。 */}
          <div aria-hidden className="pointer-events-none relative flex items-center justify-center">
            <video
              ref={videoRef}
              data-landing-video
              src={VIDEO_SRC}
              poster={VIDEO_POSTER}
              autoPlay
              muted
              loop
              playsInline
              className="h-auto w-full max-w-[260px] scale-110 mix-blend-screen sm:max-w-[360px] lg:max-w-[520px] lg:scale-125"
              style={{ filter: ORB_FILTER }}
            />
          </div>
        </div>

        {/* ============ 底部技术栈条（参照稿的厂商 logo 墙位；只列平台真在用的，见 content.ts） ============ */}
        <footer className="flex flex-wrap items-center justify-center gap-x-8 gap-y-2 px-6 pb-8 sm:gap-x-12 lg:gap-x-[100px]">
          <span className="text-[11px] font-medium uppercase tracking-[0.18em] text-gray-500 dark:text-gray-400">
            {STACK_HEADING}
          </span>
          {STACK.map((name) => (
            <span
              key={name}
              style={BRAND_FONT}
              className="text-[13px] font-semibold tracking-wide text-gray-500 dark:text-gray-400"
            >
              {name}
            </span>
          ))}
        </footer>
      </div>

      {/* ============ 登录盒子：模态卡 ============
          压在版式之上而不是塞进 hero 那一列；盒子是不透明实色（门禁 ⑥：盒内禁玻璃）。 */}
      {boxOpen && (
        <div
          data-landing-box-backdrop
          className="fixed inset-0 z-20 flex items-center justify-center bg-black/25 p-4 dark:bg-black/60"
          // 点遮罩关闭；用 mousedown 而不是 click，免得"卡内按下、拖到遮罩上松手"也算点
          onMouseDown={closeBox}
        >
          <div
            ref={boxRef}
            data-landing-box
            role="dialog"
            aria-modal="true"
            aria-labelledby="landing-box-title"
            onMouseDown={(e) => e.stopPropagation()}
            onKeyDown={onBoxKeyDown}
            className="relative w-full max-w-sm rounded-2xl border border-gray-300 bg-white p-6 shadow-2xl dark:border-white/10 dark:bg-[#18181b] sm:p-7"
          >
            <button
              type="button"
              onClick={closeBox}
              aria-label="关闭登录框"
              className="absolute right-3 top-3 rounded-lg p-1.5 text-gray-500 transition-colors hover:bg-gray-100 hover:text-gray-900 dark:text-gray-400 dark:hover:bg-white/10 dark:hover:text-white"
            >
              <X className="h-4 w-4" aria-hidden />
            </button>

            <div className="mb-5 flex items-center gap-2.5">
              <span className="flex h-9 w-9 items-center justify-center rounded-full bg-[#EDEDED] dark:bg-[#1c1c1e]">
                <Mark className={LOGO_COLOR} />
              </span>
              <div>
                <h2
                  id="landing-box-title"
                  data-landing-box-title
                  className="text-[15px] font-medium tracking-tight text-gray-900 dark:text-gray-50"
                >
                  {FORM_TITLE}
                </h2>
                <p data-landing-box-hint className="text-[11.5px] text-gray-600 dark:text-gray-400">{FORM_HINT}</p>
              </div>
            </div>

            <form data-landing-form onSubmit={handleSubmit} className="space-y-3">
              <div className="space-y-1.5">
                <label
                  htmlFor="landing-username"
                  data-landing-box-label
                  className="block text-[11.5px] font-medium text-gray-600 dark:text-gray-400"
                >
                  用户名
                </label>
                <input
                  id="landing-username"
                  ref={userRef}
                  type="text"
                  value={username}
                  onChange={(e) => {
                    setUsername(e.target.value);
                    // 输入即清除该字段的错误提示
                    if (fieldErrors.username) setFieldErrors((p) => ({ ...p, username: undefined }));
                  }}
                  autoComplete="username"
                  className={cnField(FIELD, fieldErrors.username)}
                />
                {fieldErrors.username && (
                  <p role="alert" className="text-[11.5px] font-medium text-red-600 dark:text-red-400">
                    {fieldErrors.username}
                  </p>
                )}
              </div>

              <div className="space-y-1.5">
                <label
                  htmlFor="landing-password"
                  className="block text-[11.5px] font-medium text-gray-600 dark:text-gray-400"
                >
                  密码
                </label>
                <input
                  id="landing-password"
                  type="password"
                  value={password}
                  onChange={(e) => {
                    setPassword(e.target.value);
                    if (fieldErrors.password) setFieldErrors((p) => ({ ...p, password: undefined }));
                  }}
                  autoComplete="current-password"
                  className={cnField(FIELD, fieldErrors.password)}
                />
                {fieldErrors.password && (
                  <p role="alert" className="text-[11.5px] font-medium text-red-600 dark:text-red-400">
                    {fieldErrors.password}
                  </p>
                )}
              </div>

              {error && (
                <p
                  role="alert"
                  data-landing-error
                  className="text-[11.5px] font-medium text-red-600 dark:text-red-400"
                >
                  {error}
                </p>
              )}

              <button
                type="submit"
                disabled={loading}
                className="group mt-1 inline-flex w-full items-center justify-center gap-2 rounded-xl border border-blue-600 bg-blue-600 px-5 py-2.5 text-[13px] font-medium text-white transition-all duration-200 hover:border-blue-700 hover:bg-blue-700 disabled:pointer-events-none disabled:opacity-50"
              >
                {loading ? (
                  <>
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    登录中
                  </>
                ) : (
                  <>
                    {CTA_LABEL}
                    <Arrow />
                  </>
                )}
              </button>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
