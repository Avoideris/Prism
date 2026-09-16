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
  SUBTEXT,
} from "@/components/landing/content";

/**
 * 门面页 / 登录页 —— 全屏视频 + 居中三胶囊导航 + 左下角 hero + 登录盒子（模态卡）。
 *
 * ## 这一版换掉了什么
 * 上一版是分屏式：左边一个 three.js 立方体（六面刻 pytest 用法）+ 右边实色登录卡。
 * 立方体三件套（`components/login/*`）连同 `globals.css` 里 `.login-*` 那一整段、
 * `three` / `@types/three` 两个依赖一并删除，基线 §6.4 的「登录页 3D 例外」随之销项。
 *
 * ## 三条约束，改这页之前先读
 *
 * 1. **这页跟明暗、不跟配色与材质**。全站有 8 套配色 × 明暗 × solid/glass
 *    （`lib/themes.ts`），门面只吃其中**明暗**这一维：浅色档 `#f0f0ee` 底 + `#EDEDED`
 *    胶囊 + 深蓝强调，深色档 `#101011` 底 + `#1c1c1e` 胶囊 + 浅蓝强调。
 *    颜色仍全是写死的字面量（不读 `--background` 之类的 token），换 8 套配色或切
 *    solid/glass 必须画出**完全相同**的一帧 —— `_verify_landing.mjs` ⑤ 两头都钉着：
 *    配色/材质轴必须逐字节相同，明暗轴必须**不同**（否则那个开关是假的）。
 *
 *    明暗走的是全站同一个开关（`useTheme().setMode` → `localStorage.theme` +
 *    `html.dark`），不是本页私有 state：登录前挑的档要能一路带进登录后的界面，
 *    否则一进 Topbar 就变回去，那个开关就成了只在门面生效的装饰。
 *    渲染一律用 Tailwind 的 `dark:` 变体（`darkMode: "class"`）而**不**读 `mode`
 *    状态：`layout.tsx` 的防闪脚本在首帧之前就把 `.dark` 加好了，走 CSS 就没有
 *    "先亮一下再变暗"；读 React 状态就一定会闪，因为 `useTheme` 的 `mode` 要等挂载。
 *
 * 2. **文案与数字一律来自 `components/landing/content.ts`**，不许直接写在 JSX 里。
 *    那边钉着出处（含跨语言核对后端内置函数注册表条数），理由是本仓在这个页面上栽过一次：
 *    立方体六面刻的六条 pytest 用法里有三条平台压根没有，看了十几轮没看出来。
 *
 * 3. **视频只是背景，字的可读性不许赌视频放到哪一帧**。视频之上压一层与底色同色的
 *    双向渐变（左侧 + 底部），左下角 hero 那一块因此始终接近纯底色，右上方仍是干净的
 *    视频。深色档额外多压一层满幅的暗色遮罩 —— 源视频是白棚拍摄，不压这一层的话深色页面
 *    上会糊一大块亮灰。导航胶囊与登录盒子自己都是不透明的，不依赖这层遮罩。
 *    `prefers-reduced-motion` 下视频**暂停并回到第一帧**——既是尊重设置，也让 UI
 *    取证脚本能拿到逐帧一致的截图（否则每次跑门禁背景都不一样，没法比）。
 *
 * ## 与参照稿差的两个色号（浅色档唯一的两处偏离，别"改回去"）
 * 参照稿的副文案是 `text-gray-400`、强调色是 `blue-500`。在 `#f0f0ee` 上量出来：
 * gray-400 只有 **2.22:1**、blue-500 **3.22:1**、白字压 blue-500 **3.68:1** ——
 * 三个都低于本仓自己的门禁阈值（`_verify_contrast.mjs` 的 `MIN_RATIO = 4.5`）。
 * 往深调：gray-600 **6.62:1**；蓝字用 **blue-700 5.87:1**（blue-600 只有 4.53:1，
 * 过线但只剩 0.03 余量，而 11.5px 的徽标条恰好是全页最小的字，余量该更宽不该更窄；
 * 试过加厚遮罩来挣余量 —— 三个数字一点没变，因为 hero 那块背景**已经**等于纯底色了，
 * 4.53 是这个色号自己的上限，不是遮罩不够）。填充态用 bg-blue-600 + 白字 **5.17:1**，
 * 悬停 bg-blue-700 **6.70:1**。**边框**仍留 blue-400/500：那是 UI 边界不是文字，
 * 3:1 就够（WCAG 1.4.11），边框太深会把这套克制的观感压重。
 *
 * 深色档（`#101011` 底 / `#18181b` 盒子）同样先算后用：gray-400 **7.49:1**、
 * blue-400 **7.48:1**、gray-50 **18.2:1**；填充按钮**不跟着变浅**，仍是 bg-blue-600 +
 * 白字（5.17:1）—— 换成 blue-500 白字只有 3.68:1，深色档反而更差。
 * 输入框边框两档都用 `gray-500`：压白 **4.83:1**、压 `#18181b` **3.67:1**，
 * 一个色号同时满足两档的 3:1（WCAG 1.4.11 对输入框这类可交互控件的边界要求）。
 * 以上每个数都由 `_verify_landing.mjs` ②③ 从**真实渲染像素**上明暗各重新量一遍钉住。
 */

/**
 * 背景视频与首帧 poster，两个都在 `public/landing/` 里**随仓库发布**。
 *
 * **别改回外链。** 这一版原本挂的是 `d8j0ntlcm91z4.cloudfront.net/...mp4`
 * （AI 生成视频服务的用户目录直链，也就是这段素材的出处），原注释写着
 * 「外链 CDN，取不到时页面退化成纯底色，版式不受影响」——那句话把**日常状态**
 * 当成了降级路径：这台机器的浏览器直连 CloudFront 拿到的是
 * `net::ERR_CONNECTION_CLOSED` → `readyState=0 / networkState=3 / videoWidth=0`
 * → `MEDIA_ELEMENT_ERROR: Format error`，于是门面右侧两栏**长期是一片空底色**，
 * 报障原话是「首页 3d 怎么没有了」。同一条 URL 用 curl 拿得到 206（走系统代理），
 * 浏览器直连拿不到，所以「本机能下载」证明不了「页面能播」——判据必须取
 * `<video>` 自己的状态机，见 `_verify_landing.mjs` ⑨。
 *
 * §6.4 v3 点名门面就是「全屏背景视频」，所以修法不是去掉视频、也不是恢复已销项的
 * 立方体（3D 禁令现在全站无例外），而是把这个元素从「外链、在本网络必失败」换成
 * 「同源、离线可用」。代价是仓库里多 2.7 MB 二进制，换来的是首屏不赌网络。
 *
 * poster 取的是**第一帧**（不是中间某帧）：播放从 0 开始，同画面才不跳；
 * 它还兜住"视频还没解码完"和"环境不支持该编码"两种情况——那两种下页面仍有画面。
 */
const VIDEO_SRC = "/landing/hero.mp4";
const VIDEO_POSTER = "/landing/hero-poster.jpg";

/**
 * 左下角那块的遮罩：左→右 + 下→上 两道同色渐变叠加。
 *
 * 用两道而不是一道对角渐变：hero 钉在左下角，两道正交渐变的交叠区正好是那一块，
 * 而对角渐变会把右上角也压掉一截（视频最该露出来的地方）。
 *
 * **这几个停止点已经足够，别再往厚调**。量过：hero 那一块的实际背景亮度已经等于纯
 * `#f0f0ee`（标题量出来 15.7:1，纯底色理论值 15.5:1），也就是说遮罩在那里事实上已经
 * 不透明了，视频哪一帧都影响不到字。曾把中间停止点从 26%/30% 推到 32%/36% 想给
 * 徽标条多挣点对比度余量 —— 三个数字**一点没变**，只是白挡掉更多视频。
 * 徽标条余量薄是**色号自己的上限**（blue-600 压 `#f0f0ee` 顶多 4.53:1），
 * 修法在色号那边（已改用 blue-700），不在这里。
 */
const SCRIM_LIGHT = [
  "linear-gradient(to top, rgba(240,240,238,0.94) 0%, rgba(240,240,238,0.55) 26%, rgba(240,240,238,0) 52%)",
  "linear-gradient(to right, rgba(240,240,238,0.95) 0%, rgba(240,240,238,0.60) 30%, rgba(240,240,238,0) 62%)",
].join(", ");

/**
 * 深色档遮罩。前两道与浅色档同构（只换颜色），**第三道是满幅平铺的**：
 * 源视频是白棚拍摄的机械手，整体亮度接近 `#f5f5f5`；深色页面上不压这一层，
 * 右上角会是一大块亮灰，读起来像"深色主题没做完"。压 0.62 之后那块落在 `#5a5a5a`
 * 一带 —— 仍看得出是背景影像，但不再抢眼。
 * 三层叠加后 hero 那个角的有效不透明度 ≈ 0.999，与浅色档一样等于纯底色。
 */
const SCRIM_DARK = [
  "linear-gradient(to top, rgba(16,16,17,0.96) 0%, rgba(16,16,17,0.60) 26%, rgba(16,16,17,0) 52%)",
  "linear-gradient(to right, rgba(16,16,17,0.96) 0%, rgba(16,16,17,0.65) 30%, rgba(16,16,17,0) 62%)",
  "linear-gradient(rgba(16,16,17,0.62), rgba(16,16,17,0.62))",
].join(", ");

/** 两个胶囊 + 明暗开关同色。刻意不透明——导航的可读性不依赖背景遮罩。 */
const PILL = "bg-[#EDEDED] dark:bg-[#1c1c1e]";

/** 输入框：一个边框色号同时满足两档的 3:1（见文件头）。 */
const FIELD =
  "w-full rounded-lg border border-gray-500 bg-white px-3.5 py-2.5 text-[13px] text-gray-900 outline-none transition-colors focus:border-blue-600 focus:ring-1 focus:ring-blue-600 dark:bg-[#111113] dark:text-gray-100 dark:focus:border-blue-400 dark:focus:ring-blue-400";

/** 必填校验失败的红边：往 FIELD 上追加，边框/焦点圈换成错误红。 */
function cnField(base: string, hasError: string | undefined): string {
  const err =
    "border-red-500 focus:border-red-500 focus:ring-red-500 dark:border-red-500 dark:focus:border-red-500";
  return hasError ? `${base} ${err}` : base;
}

/**
 * 品牌标记的取色。
 * 参照稿写死 `fill="rgb(84,84,84)"`，这里改走 `currentColor` + 两档色类 ——
 * 深色档得跟着变，写死的话在 `#1c1c1e` 胶囊上只剩 1.6:1，等于看不见。
 * 标记本身在 `components/brand/Mark.tsx`（侧栏品牌头用的是同一个，见 §5.38），
 * 那边一个色号都不写：这一页是写死色号的固定板，侧栏要跟 8 套配色，收进组件必错一边。
 */
const LOGO_COLOR = "text-[#545454] dark:text-[#bebebe]";

/** 尾随箭头。父级 `group` 悬停时右移 2px——四处复用，别各写一份。 */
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
   * 这样不必为了带回跳而去改守卫。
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
   * 视频上（无效），随后浏览器照样把它播起来，于是这一档形同没做。
   * 症状很隐蔽：页面看着正常，只有门禁"两次截图不一致"能抓到。
   *
   * **依赖数组必须带 `ready`**：`ready` 为 false 时组件走上面那条早退分支，压根没渲染
   * `<video>`。依赖写 `[]` 的话这个 effect 就在那一次渲染上跑掉了（此时
   * `videoRef.current` 是 null，直接早退），等 `ready` 翻成 true、视频真的挂上来时**它
   * 不会再跑**。这条是门禁抓出来的：页面看着一切正常，只有"两次截图不一致"露了馅。
   */
  useEffect(() => {
    const v = videoRef.current;
    if (!v) return;
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");

    // 这三个写成箭头 const 而不是 `function`：函数声明会被提升，TS 认为它可能在
    // 上面那句 `if (!v) return` 之前就被调用，于是 `v` 在函数体里退回 `| null`（TS18047）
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

  /** 打开登录盒子并把焦点交给用户名框。CTA、徽标条、导航链接都走这里。 */
  const openBox = useCallback((target: string | null) => {
    setNext(target);
    setBoxOpen(true);
    // 等这一帧渲染出输入框再聚焦
    requestAnimationFrame(() => userRef.current?.focus());
  }, []);

  /** 关掉盒子并把焦点还给 CTA——键盘用户不该在 Esc 之后掉回 body。 */
  const closeBox = useCallback(() => {
    setBoxOpen(false);
    setError("");
    requestAnimationFrame(() => ctaRef.current?.focus());
  }, []);

  /**
   * 模态该有的键盘行为：Esc 关闭 + Tab 在盒子里成环。
   *
   * 挂在盒子自己的 `onKeyDown` 上而不是 `document`：这页只有这一个模态，没有
   * "两个 Esc 监听打架"的问题（那种情况得改 document 捕获阶段，见第三十七轮）。
   */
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
      // 别用 `err instanceof Error ? err.message : "登录失败"`：拦截器 reject 的是
      // 后端响应体（对象），判 false 就只剩兜底那句"登录失败"——后端明明写了
      // 「用户名或密码错误」/「账号已禁用」，一个字都到不了用户眼前。
      setError(apiErrorMessage(err, "登录失败"));
    } finally {
      setLoading(false);
    }
  }

  // 会话恢复期间给一块同底色的空板：别先闪一下门面再跳走
  if (!ready) {
    return <div className="min-h-screen bg-[#f0f0ee] dark:bg-[#101011]" />;
  }

  return (
    <div data-landing className="relative min-h-screen overflow-hidden bg-[#f0f0ee] dark:bg-[#101011]">
      {/* ——— 背景视频：铺满，等比裁切。src/poster 都是同源静态资源，见文件上方那段 ——— */}
      <video
        ref={videoRef}
        data-landing-video
        src={VIDEO_SRC}
        poster={VIDEO_POSTER}
        autoPlay
        muted
        loop
        playsInline
        aria-hidden
        className="absolute inset-0 h-full w-full object-cover"
      />

      {/* ——— 遮罩：左下角那一块压到接近纯底色，右上方留给视频 ———
          两档各一层、用 opacity 交叉淡入，而不是在 style 里按状态选渐变：
          `dark:` 变体走 CSS，首帧就是对的（读 React 状态会先亮一下再变暗）。 */}
      <div data-landing-scrim aria-hidden className="absolute inset-0 z-[1]">
        <div
          className="absolute inset-0 transition-opacity duration-300 dark:opacity-0"
          style={{ background: SCRIM_LIGHT }}
        />
        <div
          data-landing-scrim-dark
          className="absolute inset-0 opacity-0 transition-opacity duration-300 dark:opacity-100"
          style={{ background: SCRIM_DARK }}
        />
      </div>

      <div className="relative z-10 flex min-h-screen flex-col">
        {/* ============ 导航：居中三胶囊（标记 / 链接 / 明暗） ============ */}
        <nav
          data-landing-nav
          className="flex items-center justify-center gap-2 px-4 pt-4 sm:gap-3 sm:px-8 sm:pt-6"
        >
          <div
            data-landing-mark
            className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-full sm:h-11 sm:w-11 ${PILL}`}
            title="ATP 自动化测试平台"
          >
            <Mark className={LOGO_COLOR} />
          </div>

          <div className={`flex items-center gap-4 rounded-xl px-4 py-2.5 sm:gap-10 sm:px-8 sm:py-3 ${PILL}`}>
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
          </div>

          {/* 明暗开关：全站同一个（写 localStorage.theme + html.dark），登录后继续生效。
              图标画的是**点下去会变成的那一档**（浅色档显示月亮），所以两个图标都渲染、
              由 CSS 决定谁露脸 —— 读 `mode` 状态会在挂载前空一帧。 */}
          <button
            type="button"
            data-landing-theme-toggle
            aria-label="切换明暗外观"
            onClick={() =>
              setMode(document.documentElement.classList.contains("dark") ? "light" : "dark")
            }
            className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-full text-[#545454] transition-colors hover:text-gray-900 dark:text-[#bebebe] dark:hover:text-white sm:h-11 sm:w-11 ${PILL}`}
          >
            <Moon className="h-[18px] w-[18px] dark:hidden" aria-hidden />
            <Sun className="hidden h-[18px] w-[18px] dark:block" aria-hidden />
          </button>
        </nav>

        {/* ============ hero：左下角，一列 320px ============ */}
        <div className="flex flex-1 items-end px-6 pb-10 sm:px-12 sm:pb-16 md:px-20 lg:px-28 lg:pb-20">
          <div data-landing-hero className="max-w-xs">
            <a
              href="/dashboard"
              data-landing-badge
              onClick={(e) => {
                e.preventDefault();
                openBox(null);
              }}
              className="group mb-3 inline-flex items-center gap-1.5 text-[11.5px] font-medium text-blue-700 transition-colors hover:text-blue-800 dark:text-blue-400 dark:hover:text-blue-300"
            >
              {BADGE}
              <Arrow />
            </a>

            <h1
              data-landing-headline
              className="mb-3 text-[1.5rem] font-medium leading-[1.15] tracking-tight text-gray-900 dark:text-gray-50 sm:text-[1.75rem]"
            >
              {HEADLINE}
            </h1>

            <p data-landing-subtext className="mb-3 text-[13px] font-normal text-gray-600 dark:text-gray-400">
              {SUBTEXT}
            </p>

            <button
              ref={ctaRef}
              type="button"
              data-landing-cta
              onClick={() => openBox(null)}
              className="group inline-flex items-center gap-2 rounded-full border border-blue-400 px-5 py-2.5 text-[13px] font-medium text-blue-700 transition-all duration-200 hover:border-blue-600 hover:bg-blue-600 hover:text-white dark:border-blue-500 dark:text-blue-400 dark:hover:border-blue-600 dark:hover:bg-blue-600 dark:hover:text-white"
            >
              {CTA_LABEL}
              <Arrow />
            </button>
          </div>
        </div>
      </div>

      {/* ============ 登录盒子：模态卡 ============
          压在版式之上而不是塞进 hero 那一列：hero 只有 320px 宽，表单挤进去会把
          参照稿的静止版式撑变形；盒子浮起来则关掉之后一切原样。 */}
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
              <span className={`flex h-9 w-9 items-center justify-center rounded-full ${PILL}`}>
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
                className="group mt-1 inline-flex w-full items-center justify-center gap-2 rounded-full border border-blue-600 bg-blue-600 px-5 py-2.5 text-[13px] font-medium text-white transition-all duration-200 hover:border-blue-700 hover:bg-blue-700 disabled:pointer-events-none disabled:opacity-50"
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
