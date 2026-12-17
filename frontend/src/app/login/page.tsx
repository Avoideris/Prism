"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import {
  Activity,
  ArrowDownRight,
  ArrowRight,
  Bot,
  Check,
  ChevronRight,
  CircleHelp,
  ClipboardCheck,
  Database,
  Eye,
  EyeOff,
  FileCheck2,
  Layers3,
  Loader2,
  Moon,
  Play,
  ShieldCheck,
  Sun,
  Workflow,
  X,
} from "lucide-react";
import { useAuth } from "@/lib/auth";
import { apiErrorMessage, nextAfterOpeningLogin, safeNext } from "@/lib/api";
import { useTheme } from "@/lib/useTheme";
import { Mark } from "@/components/brand/Mark";
import { LoginMascots, type MascotMood } from "@/components/auth/LoginMascots";

const FIELD =
  "w-full rounded-md border border-input bg-background px-3.5 py-3 text-sm text-foreground outline-none transition-colors focus:border-ring focus:ring-2 focus:ring-ring/20";
const FOCUSABLE = 'button:not([disabled]), input:not([disabled]), a[href]';

const capabilities = [
  {
    icon: Layers3,
    title: "测试设计有据可查",
    description: "集中维护接口、元素、用例与套件，让测试资产结构清晰、持续可复用。",
  },
  {
    icon: Play,
    title: "自动化执行可追踪",
    description: "从执行计划启动测试，在记录与报告中回看每次运行的结果。",
  },
  {
    icon: Bot,
    title: "AI 辅助测试准备",
    description: "导入需求资料生成用例草稿，经过审核后再进入正式测试流程。",
  },
];

const workflow = [
  { number: "01", title: "整理需求", detail: "汇集接口说明与产品资料", icon: Database },
  { number: "02", title: "设计用例", detail: "管理接口、用例及测试套件", icon: ClipboardCheck },
  { number: "03", title: "执行验证", detail: "运行自动化任务并跟踪状态", icon: Activity },
  { number: "04", title: "复盘结果", detail: "查看报告并沉淀测试结论", icon: FileCheck2 },
];

const modules = [
  { title: "测试设计", items: ["接口管理", "用例管理", "用例套件", "AI 测试工坊"], icon: Workflow },
  { title: "测试执行", items: ["执行记录", "定时任务", "CI 触发", "报告管理"], icon: Activity },
  { title: "项目协作", items: ["项目管理", "环境管理", "数据管理", "权限与审计"], icon: ShieldCheck },
];

const previewRows = [
  { name: "用户登录与会话校验", type: "接口用例", status: "通过", tone: "text-success" },
  { name: "订单查询参数边界", type: "回归套件", status: "待运行", tone: "text-muted-foreground" },
  { name: "AI 生成用例审核", type: "测试设计", status: "审核中", tone: "text-vermilion" },
];

export default function LoginPage() {
  const router = useRouter();
  const { login, token, ready } = useAuth();
  const { setMode } = useTheme();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<{ username?: string; password?: string }>({});
  const [mood, setMood] = useState<MascotMood>("idle");
  const [pwdVisible, setPwdVisible] = useState(false);
  const [boxOpen, setBoxOpen] = useState(false);
  const [next, setNext] = useState<string | null>(null);
  const userRef = useRef<HTMLInputElement>(null);
  const ctaRef = useRef<HTMLButtonElement>(null);
  const boxRef = useRef<HTMLDivElement>(null);
  const returnFocusRef = useRef<HTMLElement | null>(null);
  const moodTimer = useRef<number | null>(null);

  useEffect(() => {
    setNext(safeNext(new URLSearchParams(window.location.search).get("next")));
  }, []);

  useEffect(() => {
    if (ready && token) router.replace(next ?? "/dashboard");
  }, [ready, token, next, router]);

  const openBox = useCallback((target?: string | null) => {
    returnFocusRef.current = document.activeElement instanceof HTMLElement
      ? document.activeElement
      : ctaRef.current;
    setNext((current) => nextAfterOpeningLogin(current, target));
    setBoxOpen(true);
  }, []);

  const closeBox = useCallback(() => {
    setBoxOpen(false);
    setError("");
  }, []);

  const wasOpen = useRef(false);
  useEffect(() => {
    if (boxOpen) userRef.current?.focus();
    else if (wasOpen.current) {
      (returnFocusRef.current ?? ctaRef.current)?.focus();
      returnFocusRef.current = null;
    }
    wasOpen.current = boxOpen;
  }, [boxOpen]);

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

  const flashMood = useCallback((m: MascotMood, ms?: number) => {
    setMood(m);
    if (moodTimer.current !== null) window.clearTimeout(moodTimer.current);
    if (ms) moodTimer.current = window.setTimeout(() => setMood("idle"), ms);
  }, []);

  const togglePwdVisible = useCallback(() => {
    setPwdVisible((v) => !v);
    setMood((m) => (m === "password" ? "peek" : m === "peek" ? "password" : m));
  }, []);

  const onUsernameFocus = useCallback(() => setMood("typing"), []);
  const onUsernameBlur = useCallback(() => setMood("idle"), []);
  const onPasswordFocus = useCallback(() => setMood(pwdVisible ? "peek" : "password"), [pwdVisible]);
  const onPasswordBlur = useCallback(() => setMood("idle"), []);

  useEffect(() => () => {
    if (moodTimer.current !== null) window.clearTimeout(moodTimer.current);
  }, []);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    const errs: { username?: string; password?: string } = {};
    if (!username.trim()) errs.username = "请输入用户名";
    if (!password.trim()) errs.password = "请输入密码";
    setFieldErrors(errs);
    if (Object.keys(errs).length) return;
    setError("");
    setLoading(true);
    try {
      await login(username, password);
      setMood("success");
      router.replace(next ?? "/dashboard");
    } catch (err: unknown) {
      setError(apiErrorMessage(err, "登录失败"));
      flashMood("error", 2000);
    } finally {
      setLoading(false);
    }
  }

  if (!ready) return <div className="min-h-screen bg-background" />;

  return (
    <div data-landing className="min-h-screen overflow-hidden bg-background text-foreground">
      <header className="sticky top-0 z-20 border-b border-border/80 bg-background/95 backdrop-blur">
        <nav
          data-landing-nav
          aria-label="主导航"
          className="mx-auto flex h-[72px] w-full max-w-pro items-center justify-between gap-3 px-4 sm:px-6 lg:px-10"
        >
          <div data-landing-mark className="flex shrink-0 items-center gap-2.5 rounded-full">
            <span className="flex h-10 w-10 items-center justify-center rounded-lg bg-primary text-primary-foreground">
              <Mark />
            </span>
            <span className="text-lg font-semibold text-foreground">Prism</span>
          </div>

          <div className="hidden items-center gap-1 rounded-xl border border-border bg-card p-1.5 md:flex">
            <a
              href="/dashboard"
              onClick={(e) => { e.preventDefault(); openBox(); }}
              className="rounded-lg px-3 py-2 text-sm font-medium text-foreground transition-colors duration-200 hover:bg-muted"
            >
              登录入口
            </a>
            <a href="#capabilities" className="rounded-lg px-3 py-2 text-sm text-muted-foreground transition-colors duration-200 hover:bg-muted hover:text-foreground">平台能力</a>
            <a href="#workflow" className="rounded-lg px-3 py-2 text-sm text-muted-foreground transition-colors duration-200 hover:bg-muted hover:text-foreground">工作流程</a>
            <a href="#modules" className="rounded-lg px-3 py-2 text-sm text-muted-foreground transition-colors duration-200 hover:bg-muted hover:text-foreground">功能模块</a>
          </div>

          <div className="flex shrink-0 items-center gap-2">
            <button data-ui-control="button"
              type="button"
              data-landing-theme-toggle
              aria-label="切换明暗主题"
              title="切换明暗主题"
              onClick={() => setMode(document.documentElement.classList.contains("dark") ? "light" : "dark")}
              className="flex h-10 w-10 items-center justify-center rounded-lg border border-border bg-card text-foreground transition-colors hover:bg-muted"
            >
              <Moon className="h-[18px] w-[18px] dark:hidden" aria-hidden="true" />
              <Sun className="hidden h-[18px] w-[18px] dark:block" aria-hidden="true" />
            </button>
            <button data-ui-control="button"
              type="button"
              onClick={() => openBox()}
              className="inline-flex h-10 items-center gap-2 rounded-lg bg-primary px-4 text-sm font-medium text-primary-foreground transition-colors hover:opacity-90"
            >
              登录平台 <ArrowRight className="h-4 w-4" aria-hidden="true" />
            </button>
          </div>
        </nav>
      </header>

      <main>
        <section id="top" className="relative border-b border-border bg-background">
          <div className="mx-auto grid w-full max-w-pro items-center gap-12 px-4 py-16 sm:px-6 sm:py-20 lg:grid-cols-[0.92fr_1.08fr] lg:gap-14 lg:px-10 lg:py-24">
            <div data-landing-hero className="max-w-2xl">
              <div data-landing-badge className="mb-6 inline-flex items-center gap-2 rounded-md border border-border bg-card px-3 py-1.5 text-sm font-medium text-primary">
                <span className="h-2 w-2 rounded-full bg-vermilion" aria-hidden="true" />
                Prism API 自动化测试平台
              </div>
              <h1 data-landing-headline className="mb-5 max-w-2xl text-[2.25rem] font-semibold leading-[1.18] text-foreground sm:text-[3rem] lg:text-[3.5rem]">
                测试设计、执行与报告，统一在一个工作台
              </h1>
              <p data-landing-subtext className="mb-8 max-w-xl text-base leading-7 text-muted-foreground sm:text-lg">
                从接口与用例管理，到自动化执行、AI 辅助设计和报告分析，把团队的测试流程连成闭环。
              </p>
              <div className="flex flex-wrap items-center gap-3">
                <button data-ui-control="button"
                  ref={ctaRef}
                  type="button"
                  data-landing-cta
                  onClick={() => openBox()}
                  className="group inline-flex h-12 items-center gap-2 rounded-lg bg-primary px-6 text-sm font-semibold text-primary-foreground transition-colors hover:opacity-90"
                >
                  立即体验 <ChevronRight className="h-4 w-4 transition-transform group-hover:translate-x-0.5" aria-hidden="true" />
                </button>
                <a href="#capabilities" className="inline-flex h-12 items-center gap-2 rounded-lg border border-border bg-card px-5 text-sm font-medium text-foreground transition-colors hover:bg-muted">
                  了解平台能力 <ArrowDownRight className="h-4 w-4" aria-hidden="true" />
                </a>
              </div>
              <div className="mt-8 flex flex-wrap gap-x-6 gap-y-2 text-sm text-muted-foreground">
                {["需求与用例", "自动化执行", "报告复盘"].map((item) => (
                  <span key={item} className="inline-flex items-center gap-2"><Check className="h-4 w-4 text-success" aria-hidden="true" />{item}</span>
                ))}
              </div>
            </div>

            <div aria-label="Prism 工作台界面示意" className="relative min-w-0">
              <div className="overflow-hidden rounded-xl border border-border bg-card shadow-e3">
                <div className="flex h-12 items-center justify-between border-b border-border px-4 sm:px-5">
                  <div className="flex items-center gap-2"><span className="h-2.5 w-2.5 rounded-full bg-destructive/80" /><span className="h-2.5 w-2.5 rounded-full bg-warning" /><span className="h-2.5 w-2.5 rounded-full bg-success" /></div>
                  <span className="text-xs font-medium text-muted-foreground">Prism / 测试工作台</span>
                  <span className="h-7 w-7 rounded-full bg-muted" aria-hidden="true" />
                </div>
                <div className="grid min-h-[330px] grid-cols-[132px_1fr] sm:grid-cols-[176px_1fr]">
                  <aside className="border-r border-border bg-muted/50 p-3 sm:p-4" aria-label="工作台示意导航">
                    <p className="mb-3 px-2 text-[11px] font-medium text-muted-foreground">工作空间</p>
                    {["数据总览", "项目管理", "测试设计", "测试执行"].map((item, i) => (
                      <div key={item} className={`mb-1 flex items-center gap-2 rounded-md px-2 py-2 text-xs ${i === 2 ? "bg-primary text-primary-foreground" : "text-muted-foreground"}`}>
                        <span className={`h-1.5 w-1.5 rounded-full ${i === 2 ? "bg-primary-foreground" : "bg-border"}`} aria-hidden="true" />{item}
                      </div>
                    ))}
                  </aside>
                  <div className="min-w-0 p-4 sm:p-6">
                    <div className="mb-5 flex flex-wrap items-start justify-between gap-3">
                      <div><p className="text-xs text-muted-foreground">项目 / 测试设计</p><h2 className="mt-1 text-lg font-semibold text-foreground">测试资产</h2></div>
                      <span className="inline-flex items-center gap-1.5 rounded-md border border-border px-2.5 py-1.5 text-xs text-muted-foreground"><CircleHelp className="h-3.5 w-3.5" aria-hidden="true" />工作台示意</span>
                    </div>
                    <div className="mb-5 grid grid-cols-3 gap-2 sm:gap-3">
                      {[{ label: "用例管理", icon: ClipboardCheck }, { label: "自动化执行", icon: Activity }, { label: "质量报告", icon: FileCheck2 }].map(({ label, icon: Icon }) => (
                        <div key={label} className="min-w-0 rounded-lg border border-border bg-background p-2.5 sm:p-3.5">
                          <Icon className="mb-2 h-4 w-4 text-primary" aria-hidden="true" />
                          <p className="truncate text-[11px] font-medium text-foreground sm:text-xs">{label}</p>
                        </div>
                      ))}
                    </div>
                    <div className="overflow-hidden rounded-lg border border-border">
                      <div className="grid grid-cols-[1fr_auto] gap-3 border-b border-border bg-muted/60 px-3 py-2 text-[11px] font-medium text-muted-foreground sm:grid-cols-[1fr_100px_72px] sm:px-4">
                        <span>测试资产</span><span className="hidden sm:block">类型</span><span>状态</span>
                      </div>
                      {previewRows.map((row) => (
                        <div key={row.name} className="grid grid-cols-[1fr_auto] gap-3 border-b border-border/70 px-3 py-3 last:border-0 sm:grid-cols-[1fr_100px_72px] sm:px-4">
                          <span className="truncate text-xs text-foreground">{row.name}</span><span className="hidden text-xs text-muted-foreground sm:block">{row.type}</span><span className={`whitespace-nowrap text-xs font-medium ${row.tone}`}>{row.status}</span>
                        </div>
                      ))}
                    </div>
                  </div>
                </div>
              </div>
              <div className="absolute -bottom-5 -left-3 hidden items-center gap-3 rounded-lg border border-border bg-card px-4 py-3 shadow-e2 sm:flex">
                <span className="flex h-9 w-9 items-center justify-center rounded-md bg-vermilion/10 text-vermilion"><Workflow className="h-4 w-4" aria-hidden="true" /></span>
                <div><p className="text-xs font-semibold text-foreground">需求到报告</p><p className="text-[11px] text-muted-foreground">测试流程持续可追踪</p></div>
              </div>
            </div>
          </div>
        </section>

        <section id="capabilities" className="scroll-mt-20 border-b border-border bg-muted/45">
          <div className="mx-auto w-full max-w-pro px-4 py-16 sm:px-6 sm:py-20 lg:px-10 lg:py-24">
            <div className="mb-10 max-w-2xl sm:mb-12">
              <p className="mb-3 text-sm font-semibold text-primary">平台能力</p>
              <h2 className="text-2xl font-semibold leading-tight text-foreground sm:text-3xl">让测试工作从准备到复盘都有清晰路径</h2>
              <p className="mt-4 text-base leading-7 text-muted-foreground">围绕团队日常测试协作组织核心能力，减少流程切换，让结果更容易沉淀。</p>
            </div>
            <div className="grid gap-4 md:grid-cols-3">
              {capabilities.map(({ icon: Icon, title, description }, index) => (
                <article key={title} className="rounded-lg border border-border bg-card p-5 shadow-e1 sm:p-6">
                  <div className={`mb-5 flex h-11 w-11 items-center justify-center rounded-md ${index === 1 ? "bg-vermilion/10 text-vermilion" : "bg-primary/10 text-primary"}`}>
                    <Icon className="h-5 w-5" aria-hidden="true" />
                  </div>
                  <h3 className="text-lg font-semibold text-foreground">{title}</h3>
                  <p className="mt-2 text-sm leading-6 text-muted-foreground">{description}</p>
                </article>
              ))}
            </div>
          </div>
        </section>

        <section id="workflow" className="scroll-mt-20 border-b border-border bg-background">
          <div className="mx-auto w-full max-w-pro px-4 py-16 sm:px-6 sm:py-20 lg:px-10 lg:py-24">
            <div className="mb-10 flex flex-col justify-between gap-4 sm:mb-12 sm:flex-row sm:items-end">
              <div className="max-w-2xl"><p className="mb-3 text-sm font-semibold text-primary">工作流程</p><h2 className="text-2xl font-semibold leading-tight text-foreground sm:text-3xl">从需求输入到测试结论，步骤连贯</h2></div>
              <p className="max-w-md text-sm leading-6 text-muted-foreground">把测试资产、自动化执行和报告结果放进同一条协作链路，方便团队持续迭代。</p>
            </div>
            <div className="grid border-y border-border sm:grid-cols-2 lg:grid-cols-4">
              {workflow.map(({ number, title, detail, icon: Icon }, index) => (
                <div key={number} className={`relative flex min-h-[176px] flex-col border-border px-5 py-6 ${index < workflow.length - 1 ? "border-b sm:border-r lg:border-b-0" : ""}`}>
                  <div className="mb-6 flex items-center justify-between"><span className="text-xs font-semibold text-primary">{number}</span><Icon className="h-5 w-5 text-muted-foreground" aria-hidden="true" /></div>
                  <h3 className="text-base font-semibold text-foreground">{title}</h3><p className="mt-2 text-sm text-muted-foreground">{detail}</p>
                </div>
              ))}
            </div>
          </div>
        </section>

        <section id="modules" className="scroll-mt-20 border-b border-border bg-muted/45">
          <div className="mx-auto w-full max-w-pro px-4 py-16 sm:px-6 sm:py-20 lg:px-10 lg:py-24">
            <div className="mb-10 max-w-2xl sm:mb-12"><p className="mb-3 text-sm font-semibold text-primary">功能模块</p><h2 className="text-2xl font-semibold leading-tight text-foreground sm:text-3xl">按团队工作方式组合测试工具</h2></div>
            <div className="divide-y divide-border border-y border-border">
              {modules.map(({ title, items, icon: Icon }, index) => (
                <div key={title} className="grid gap-4 py-6 sm:grid-cols-[220px_1fr] sm:items-center sm:gap-8 sm:py-8">
                  <div className="flex items-center gap-3"><span className={`flex h-10 w-10 items-center justify-center rounded-md ${index === 2 ? "bg-vermilion/10 text-vermilion" : "bg-primary/10 text-primary"}`}><Icon className="h-5 w-5" aria-hidden="true" /></span><h3 className="text-base font-semibold text-foreground">{title}</h3></div>
                  <ul className="flex flex-wrap gap-2" aria-label={`${title}子功能`}>
                    {items.map((item) => <li key={item} className="rounded-md border border-border bg-card px-3 py-2 text-sm text-muted-foreground">{item}</li>)}
                  </ul>
                </div>
              ))}
            </div>
          </div>
        </section>

        <section className="bg-background">
          <div className="mx-auto flex w-full max-w-pro flex-col items-start justify-between gap-6 px-4 py-16 sm:px-6 sm:py-20 md:flex-row md:items-center lg:px-10 lg:py-24">
            <div className="max-w-2xl"><p className="mb-3 text-sm font-semibold text-primary">Prism 测试工作台</p><h2 className="text-2xl font-semibold leading-tight text-foreground sm:text-3xl">从下一轮测试开始，让过程和结果都可追踪</h2><p className="mt-4 text-base leading-7 text-muted-foreground">使用已开通的平台账号进入工作台，继续管理项目与测试任务。</p></div>
            <button data-ui-control="button" type="button" onClick={() => openBox()} className="inline-flex h-12 shrink-0 items-center gap-2 rounded-lg bg-primary px-6 text-sm font-semibold text-primary-foreground transition-colors hover:opacity-90">登录并开始 <ArrowRight className="h-4 w-4" aria-hidden="true" /></button>
          </div>
        </section>
      </main>

      <footer className="border-t border-border bg-muted/45">
        <div className="mx-auto flex w-full max-w-pro flex-col gap-3 px-4 py-6 text-sm text-muted-foreground sm:flex-row sm:items-center sm:justify-between sm:px-6 lg:px-10">
          <div className="flex items-center gap-2"><Mark className="h-5 w-5 text-primary" /><span className="font-medium text-foreground">Prism</span><span>API 自动化测试平台</span></div>
          <a href="#top" className="inline-flex items-center gap-1 transition-colors duration-200 hover:text-foreground">返回顶部 <ArrowRight className="h-3.5 w-3.5 -rotate-45" aria-hidden="true" /></a>
        </div>
      </footer>

      {boxOpen && (
        <div
          data-landing-box-backdrop
          className="fixed inset-0 z-30 flex items-center justify-center bg-black/45 p-4"
          onMouseDown={(e) => { if (e.target === e.currentTarget) closeBox(); }}
        >
          <div
            ref={boxRef}
            data-landing-box
            role="dialog"
            aria-modal="true"
            aria-labelledby="landing-box-title"
            onKeyDown={onBoxKeyDown}
            className="relative max-h-[calc(100dvh-2rem)] w-full max-w-lg overflow-y-auto rounded-xl border border-border bg-card p-6 text-card-foreground shadow-e4 sm:p-7"
          >
            <button data-ui-control="button" type="button" onClick={closeBox} aria-label="关闭登录框" className="absolute right-3 top-3 flex h-10 w-10 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted hover:text-foreground">
              <X className="h-4 w-4" aria-hidden="true" />
            </button>
            <div className="mb-6 flex items-center gap-3 pr-8">
              <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-md bg-primary text-primary-foreground"><Mark /></span>
              <div><h2 id="landing-box-title" data-landing-box-title className="text-base font-semibold text-foreground">登录 Prism</h2><p data-landing-box-hint className="mt-0.5 text-xs leading-5 text-muted-foreground">使用已开通的平台账号登录。</p></div>
            </div>
            <div className="grid gap-5 sm:grid-cols-[128px_1fr] sm:items-center">
              <div className="rounded-xl bg-muted/40 p-3">
                <LoginMascots mood={mood} />
              </div>
              <form data-landing-form onSubmit={handleSubmit} className="space-y-4">
              <div className="space-y-1.5">
                <label htmlFor="landing-username" data-landing-box-label className="block text-sm font-medium text-foreground">用户名</label>
                <input id="landing-username" ref={userRef} data-ui-control="field" type="text" value={username} onChange={(e) => { setUsername(e.target.value); if (fieldErrors.username) setFieldErrors((p) => ({ ...p, username: undefined })); }} onFocus={onUsernameFocus} onBlur={onUsernameBlur} autoComplete="username" aria-invalid={!!fieldErrors.username} className={fieldErrors.username ? `${FIELD} border-destructive focus:border-destructive focus:ring-destructive/20` : FIELD} />
                {fieldErrors.username && <p role="alert" className="text-sm font-medium text-destructive">{fieldErrors.username}</p>}
              </div>
              <div className="space-y-1.5">
                <label htmlFor="landing-password" className="block text-sm font-medium text-foreground">密码</label>
                <div className="relative">
                  <input id="landing-password" data-ui-control="field" type={pwdVisible ? "text" : "password"} value={password} onChange={(e) => { setPassword(e.target.value); if (fieldErrors.password) setFieldErrors((p) => ({ ...p, password: undefined })); }} onFocus={onPasswordFocus} onBlur={onPasswordBlur} autoComplete="current-password" aria-invalid={!!fieldErrors.password} className={`w-full rounded-md border border-input bg-background pl-3.5 pr-11 py-3 text-sm text-foreground outline-none transition-colors focus:border-ring focus:ring-2 focus:ring-ring/20${fieldErrors.password ? " border-destructive focus:border-destructive focus:ring-destructive/20" : ""}`} />
                  <button data-ui-control="button" type="button" onClick={togglePwdVisible} onMouseDown={(e) => e.preventDefault()} aria-label={pwdVisible ? "隐藏密码" : "显示密码"} className="absolute inset-y-0 right-0 flex w-11 items-center justify-center text-muted-foreground transition-colors hover:text-foreground">
                    {pwdVisible ? <EyeOff className="h-4 w-4" aria-hidden="true" /> : <Eye className="h-4 w-4" aria-hidden="true" />}
                  </button>
                </div>
                {fieldErrors.password && <p role="alert" className="text-sm font-medium text-destructive">{fieldErrors.password}</p>}
              </div>
              {error && <p role="alert" data-landing-error className="text-sm font-medium text-destructive">{error}</p>}
              <button data-ui-control="button" type="submit" disabled={loading} className="inline-flex h-11 w-full items-center justify-center gap-2 rounded-lg bg-primary px-5 text-sm font-semibold text-primary-foreground transition-colors hover:opacity-90 disabled:pointer-events-none disabled:opacity-50">
                {loading ? <><Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />登录中</> : <>登录平台 <ArrowRight className="h-4 w-4" aria-hidden="true" /></>}
              </button>
              <p className="text-center text-xs leading-5 text-muted-foreground">首次访问请联系管理员开通账号。</p>
            </form>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
