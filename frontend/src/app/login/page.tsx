"use client";

import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/lib/auth";
import { useTheme } from "@/lib/useTheme";
import { Input } from "@/components/ui";
import { Sun, Moon, Palette, Check, Sparkles } from "lucide-react";
import { cn } from "@/lib/utils";

/**
 * 企业级 3D 登录页 —— 分屏式：左 3D 视觉叙事 + 右磨砂玻璃登录卡。
 *
 * 主题适配：全站唯一真相来源 useTheme（7 套配色 × 明暗 × solid/glass）。
 *   - 3D 几何体面：渐变/描边/光晕全走主题 token（primary/accent/vermilion），
 *     换配色/明暗 0 编码即变色。
 *   - 背景光晕：与 AppShell::before 同款主题色相径向渐变，明暗自动切深浅。
 *   - 登录卡：data-surface="panel" + glass 材质 → 自动磨砂玻璃，继承全站手感。
 *
 * 约束规避：玻璃面祖先禁用 transform（新建 backdrop root 使模糊采样空背景闪白）。
 *   3D 几何体沉淀在 .login-stage 独立子树（绝对定位、z-index 垫底），
 *   与 .login-card 物理隔离——几何体的 transform 不会成为玻璃卡的祖先合成层。
 */
/** 小立方体：浮岛用。
 *  原来的浮岛是单个 .login-face，无论舞台怎么转都是一张纸片——正面看是方块、
 *  侧面看是一条线，把中心立方体好不容易撑起来的体积感又拉平了。这里补全六面，
 *  translateZ 恒取边长一半，顶/底面带定向打光。 */
function MiniCube({ size, variant }: { size: number; variant?: "accent" | "vermilion" }) {
  const half = size / 2;
  // 不加圆角：六个面各自圆角后，相邻两面的圆角在轮廓上留出缺口，看着像两片错开的
  // 圆角瓷砖而不是一个立方体（中心大立方体就是直角，所以读得干净）。
  const face = `login-face${variant ? ` login-face--${variant}` : ""}`;
  // 左右两面挂 --side 压暗一档：小立方体六面同色，不分明暗就只是块折纸。
  const side = `${face} login-face--side`;
  return (
    <>
      <div className={face} style={{ transform: `translateZ(${half}px)` }} />
      <div className={face} style={{ transform: `rotateY(180deg) translateZ(${half}px)` }} />
      <div className={side} style={{ transform: `rotateY(90deg) translateZ(${half}px)` }} />
      <div className={side} style={{ transform: `rotateY(-90deg) translateZ(${half}px)` }} />
      <div className={`${face} login-face--up`} style={{ transform: `rotateX(90deg) translateZ(${half}px)` }} />
      <div className={`${face} login-face--down`} style={{ transform: `rotateX(-90deg) translateZ(${half}px)` }} />
    </>
  );
}

export default function LoginPage() {
  const router = useRouter();
  const { login, token, ready, hydrate } = useAuth();
  // 不预填凭据：登录页对未认证访问者公开，预填等于把账号密码摆在门口。
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  // 登录页独立于 (main) 布局，需要自己触发会话恢复，否则 ready 永远为 false
  useEffect(() => {
    hydrate();
  }, [hydrate]);

  useEffect(() => {
    if (ready && token) router.replace("/dashboard");
  }, [ready, token, router]);

  // 主题切换器状态（复用全站 useTheme）
  const { scheme, toggle, setScheme, setMaterial, schemes, isDark, isGlass } =
    useTheme();
  const [paletteOpen, setPaletteOpen] = useState(false);
  const paletteRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    function onClick(e: MouseEvent) {
      if (paletteRef.current && !paletteRef.current.contains(e.target as Node)) {
        setPaletteOpen(false);
      }
    }
    document.addEventListener("mousedown", onClick);
    return () => document.removeEventListener("mousedown", onClick);
  }, []);

  // 鼠标视差：微调舞台整体 rotateX/Y，几何体跟随（舞台在玻璃卡之外，安全）
  const stageRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const handler = (e: MouseEvent) => {
      const el = stageRef.current;
      if (!el) return;
      const rect = el.getBoundingClientRect();
      const px = (e.clientX - rect.left) / rect.width - 0.5; // -0.5..0.5
      const py = (e.clientY - rect.top) / rect.height - 0.5;
      // 幅度给足（±13°/±19°）：视差是"这东西真有厚度"最直接的证据，
      // 原来的 ±5°/±7° 几乎看不出在动。配 CSS 里 120ms 的过渡消抖。
      el.style.transform = `rotateX(${(-py * 26).toFixed(2)}deg) rotateY(${(px * 38).toFixed(2)}deg)`;
    };
    window.addEventListener("mousemove", handler);
    return () => window.removeEventListener("mousemove", handler);
  }, []);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setLoading(true);
    try {
      await login(username, password);
      router.push("/dashboard");
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "登录失败");
    } finally {
      setLoading(false);
    }
  }

  if (!ready) {
    return (
      <div className="flex h-screen items-center justify-center text-small text-muted-foreground">
        加载中…
      </div>
    );
  }

  return (
    <div
      data-app-shell
      className="relative flex min-h-screen overflow-hidden bg-background"
    >
      {/* —— 背景光晕：主题色相径向渐变，明暗自动切 —— */}
      <div className="login-aurora" aria-hidden />

      {/* —— 右上角主题切换器：明暗 + 配色 + 材质 —— */}
      <div className="absolute right-4 top-4 z-30 flex items-center gap-1 sm:right-6 sm:top-6">
        <div className="relative" ref={paletteRef}>
          <button
            aria-label="选择配色方案"
            onClick={() => setPaletteOpen((v) => !v)}
            className="rounded-md p-2 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
          >
            <Palette className="h-[18px] w-[18px]" />
          </button>
          {paletteOpen && scheme && (
            <div
              data-surface="overlay"
              className="absolute right-0 top-full z-50 mt-2 w-56 overflow-hidden rounded-md border border-border bg-popover py-1.5"
            >
              <div className="px-3 py-1.5 text-caption font-medium uppercase tracking-wide text-muted-foreground">
                配色方案
              </div>
              {schemes.map((s) => {
                const active = s.key === scheme;
                return (
                  <button
                    key={s.key}
                    onClick={() => {
                      setScheme(s.key);
                      setPaletteOpen(false);
                    }}
                    className={cn(
                      "flex w-full items-center gap-3 px-3 py-2 text-small transition-colors hover:bg-muted",
                      active ? "text-foreground" : "text-muted-foreground",
                    )}
                  >
                    <span
                      className="relative h-5 w-5 shrink-0 overflow-hidden rounded-full border border-black/10"
                      style={{
                        background: `linear-gradient(135deg, hsl(${isDark ? s.swatch.dark : s.swatch.light}), hsl(${isDark ? s.swatch.dark : s.swatch.light}) 50%, hsl(${isDark ? s.tokens.dark.background : s.tokens.light.background}))`,
                      }}
                    >
                      {s.defaultMaterial === "glass" && (
                        <span className="absolute inset-x-0 bottom-0 top-1/2 bg-white/55 backdrop-blur-[1px]" />
                      )}
                    </span>
                    <span className="flex-1 text-left">{s.name}</span>
                    {active && <Check className="h-4 w-4 text-primary" />}
                  </button>
                );
              })}
              <div className="my-1.5 h-px bg-border" />
              <button
                onClick={() => setMaterial(isGlass ? "solid" : "glass")}
                className={cn(
                  "flex w-full items-center gap-3 px-3 py-2 text-small transition-colors hover:bg-muted",
                  isGlass ? "text-foreground" : "text-muted-foreground",
                )}
              >
                <Sparkles className="h-5 w-5 shrink-0" />
                <span className="flex-1 text-left">磨砂玻璃</span>
                {isGlass && <Check className="h-4 w-4 text-primary" />}
              </button>
            </div>
          )}
        </div>

        <button
          aria-label="切换明暗"
          onClick={toggle}
          className="rounded-md p-2 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
        >
          {isDark ? (
            <Sun className="h-[18px] w-[18px]" />
          ) : (
            <Moon className="h-[18px] w-[18px]" />
          )}
        </button>
      </div>

      <div className="relative z-10 flex w-full items-center">
        {/* ============ 左：3D 视觉叙事区（lg+ 显示） ============ */}
        <div className="login-perspective relative hidden h-screen flex-1 items-center justify-center lg:flex">
          <div ref={stageRef} className="login-stage relative h-full w-full">
            {/* —— 底层柔环：慢转，纵深衬底 —— */}
            <div
              className="login-orb login-anim-ring"
              style={{ width: 420, height: 420, left: "50%", top: "50%", marginLeft: -210, marginTop: -210 }}
            >
              <div
                className="login-face rounded-full"
                style={{
                  transform: "rotateX(0deg)",
                  background: `conic-gradient(from 0deg, hsl(var(--primary) / 0.0), hsl(var(--primary) / 0.5), hsl(var(--accent) / 0.0), hsl(var(--primary) / 0.45), hsl(var(--primary) / 0.0))`,
                  boxShadow: "none",
                  border: "none",
                  opacity: 0.85,
                }}
              />
            </div>

            {/* —— 中心立方体：自转 —— */}
            <div
              className="login-orb login-anim-spin"
              style={{ width: 200, height: 200, left: "50%", top: "50%", marginLeft: -100, marginTop: -75 }}
            >
              {/* 六面：translateZ 恒为边长一半（200/2=100），少一分就散架、多一分就穿模。
                  每面刻一个 pytest 里真实存在的用法。 */}
              <div className="login-face" style={{ transform: "translateZ(100px)" }}>
                <span className="login-face__label">assert</span>
              </div>
              <div className="login-face" style={{ transform: "rotateY(180deg) translateZ(100px)" }}>
                <span className="login-face__label">conftest.py</span>
              </div>
              <div className="login-face login-face--accent" style={{ transform: "rotateY(90deg) translateZ(100px)" }}>
                <span className="login-face__label">fixture</span>
              </div>
              <div className="login-face login-face--accent" style={{ transform: "rotateY(-90deg) translateZ(100px)" }}>
                <span className="login-face__label">parametrize</span>
              </div>
              <div className="login-face login-face--vermilion login-face--up" style={{ transform: "rotateX(90deg) translateZ(100px)" }}>
                <span className="login-face__label">-n auto</span>
              </div>
              <div className="login-face login-face--vermilion login-face--down" style={{ transform: "rotateX(-90deg) translateZ(100px)" }}>
                <span className="login-face__label">--alluredir</span>
              </div>
            </div>

            {/* —— 浮岛 A：左上小立方体，独立轨道 —— */}
            <div
              className="login-orb login-anim-a"
              style={{ width: 70, height: 70, left: "26%", top: "32%" }}
            >
              <MiniCube size={70} variant="accent" />
            </div>

            {/* —— 浮岛 B：右下中立方体，独立轨道 —— */}
            <div
              className="login-orb login-anim-b"
              style={{ width: 96, height: 96, left: "66%", top: "58%" }}
            >
              <MiniCube size={96} />
            </div>

            {/* —— 浮岛 C：左下小立方体，独立轨道。
                 位置比原先上提左移：70%/34% 时它正压在「ATP 自动化测试平台」标题的
                 起笔上，两者抢同一块视觉焦点。 —— */}
            <div
              className="login-orb login-anim-c"
              style={{ width: 56, height: 56, left: "20%", top: "62%" }}
            >
              <MiniCube size={56} variant="vermilion" />
            </div>

            {/* —— 右上小点缀 —— */}
            <div
              className="login-orb login-anim-c"
              style={{ width: 44, height: 44, left: "72%", top: "26%", animationDelay: "-4s" }}
            >
              <div className="login-face login-face--accent rounded-full" />
            </div>
          </div>

          {/* —— 品牌叙事叠层（在 3D 之上，不参与 3D transform） —— */}
          <div className="pointer-events-none absolute inset-x-0 bottom-24 px-16 text-center">
            <div className="text-display font-semibold text-foreground">
              ATP 自动化测试平台
            </div>
            <p className="mx-auto mt-3 max-w-md text-body text-muted-foreground">
              用例最后都交给 pytest 跑：assert 就是断言，fixture、parametrize、多线程并发照旧能用，
              报告直出 Allure。会写脚本的按 pytest 的写法来，不写脚本的在界面上点，跑的是同一套引擎。
            </p>
            <div className="mt-6 flex items-center justify-center gap-6 text-small text-muted-foreground">
              <span className="flex items-center gap-1.5">
                <span className="h-1.5 w-1.5 rounded-full bg-primary" /> assert 断言
              </span>
              <span className="flex items-center gap-1.5">
                <span className="h-1.5 w-1.5 rounded-full bg-accent" /> fixture 夹具
              </span>
              <span className="flex items-center gap-1.5">
                <span className="h-1.5 w-1.5 rounded-full bg-vermilion" /> Allure 报告
              </span>
            </div>
          </div>
        </div>

        {/* ============ 右：磨砂玻璃登录卡 ============ */}
        <div className="flex h-screen w-full flex-col items-center justify-center px-6 lg:w-[440px] lg:shrink-0">
          <div className="login-card-in w-full max-w-sm">
            {/* 品牌 —— 拂晓蓝实心方块 + 标题，AntD Pro 登录页锚点 */}
            <div className="mb-8 flex flex-col items-center gap-3 text-center">
              <div className="flex h-12 w-12 items-center justify-center rounded-lg bg-primary text-headline font-bold text-primary-foreground shadow-e2">
                A
              </div>
              <div className="leading-tight">
                <div className="text-headline font-semibold text-foreground">
                  ATP 测试平台
                </div>
                <div className="mt-1 text-body text-muted-foreground">
                  Pytest-native AutoTest Platform
                </div>
              </div>
            </div>

            <div data-surface="panel" className="rounded-lg border border-border p-8">
              <h1 className="text-title text-foreground">登录</h1>
              <p className="mt-1 text-body text-muted-foreground">
                接口和 UI 用例，跑的都是 pytest
              </p>

              <form onSubmit={handleSubmit} className="mt-6 space-y-4">
                <div className="space-y-1.5">
                  <label className="block text-small font-medium text-foreground">
                    用户名
                  </label>
                  <Input
                    type="text"
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                    className="login-input h-9 w-full"
                    autoComplete="username"
                    required
                  />
                </div>

                <div className="space-y-1.5">
                  <label className="block text-small font-medium text-foreground">
                    密码
                  </label>
                  <Input
                    type="password"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    className="login-input h-9 w-full"
                    autoComplete="current-password"
                    required
                  />
                </div>

                {error && (
                  <div className="rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-small text-destructive">
                    {error}
                  </div>
                )}

                <button
                  type="submit"
                  disabled={loading}
                  className="h-9 w-full rounded-md bg-primary text-body text-primary-foreground shadow-e1 transition-colors hover:bg-primary/85 active:bg-primary disabled:pointer-events-none disabled:opacity-40"
                >
                  {loading ? "登录中…" : "登录"}
                </button>
              </form>

              <p className="mt-6 text-center text-caption text-faint-foreground">
                首次访问请联系管理员开通账号
              </p>
            </div>

            <p className="mt-6 text-center text-caption text-muted-foreground">
              © {new Date().getFullYear()} ATP · AutoTest Platform
            </p>
          </div>
        </div>
      </div>
    </div>
  );
}
