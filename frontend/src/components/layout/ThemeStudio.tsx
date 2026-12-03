"use client";

import { useEffect, useRef, useState, type ChangeEvent } from "react";
import { Brush, Download, RotateCcw, Upload, X } from "lucide-react";
import { cn } from "@/lib/utils";
import { useTheme } from "@/lib/useTheme";
import {
  ACCENT_SWATCHES,
  BACKGROUND_EFFECTS,
  DEFAULT_APPEARANCE,
  RADIUS_MAX,
  RADIUS_MIN,
  deserializeAppearance,
  normalizeAccent,
  serializeAppearance,
} from "@/lib/appearance";
import { ICON_BTN } from "./shellUi";

const SECTION_TITLE =
  "text-[12.5px] font-semibold tracking-[1px] text-muted-foreground";

/** 「本机 / 跟随主题」状态胶囊 */
function Scope({ local }: { local: boolean }) {
  return (
    <span
      className={cn(
        "shrink-0 rounded-full px-2 py-px text-[11.5px] leading-[18px]",
        local ? "bg-primary/10 text-primary" : "bg-muted text-muted-foreground",
      )}
    >
      {local ? "本机" : "跟随主题"}
    </span>
  );
}

/** 「恢复跟随主题」文字按钮 */
function Reset({ onClick }: { onClick: () => void }) {
  return (
    <button
      onClick={onClick}
      className="shrink-0 text-[12px] text-primary transition-colors hover:underline"
    >
      恢复跟随主题
    </button>
  );
}

/**
 * 主题工坊：右侧抽屉，一站式调整 配色方案 / 主色 / 背景效果 / 圆角 / 材质，
 * 并支持导出导入本地偏好。全部为本地偏好，无全站、无后端。
 */
export function ThemeStudio({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const {
    scheme,
    setScheme,
    schemes,
    isDark,
    isGlass,
    setMaterial,
    appearance,
    setAccent,
    setBackground,
    setRadius,
    setAppearance,
  } = useTheme();
  const fileRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = prev;
    };
  }, [open, onClose]);

  if (!open) return null;

  const current = appearance ?? DEFAULT_APPEARANCE;
  const accent = current.accent;
  const isCustomAccent = accent != null && !ACCENT_SWATCHES.includes(accent);

  const exportJson = () => {
    const blob = new Blob([serializeAppearance(current)], {
      type: "application/json",
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "prism-appearance.json";
    a.click();
    URL.revokeObjectURL(url);
  };

  const onImportFile = (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      const parsed = deserializeAppearance(String(reader.result));
      if (!parsed) {
        window.alert("主题文件格式无效，已忽略");
        return;
      }
      setAppearance(parsed);
    };
    reader.readAsText(file);
  };

  return (
    <div className="fixed inset-0 z-[60]">
      <div
        className="absolute inset-0 bg-background/[0.22]"
        onClick={onClose}
        aria-hidden
      />
      <aside
        data-surface="overlay"
        data-theme-studio=""
        role="dialog"
        aria-modal="true"
        aria-label="主题工坊"
        className="absolute inset-y-0 right-0 flex w-full flex-col md:inset-y-3 md:right-3 md:w-[calc(100vw_-_24px)] md:max-w-[420px]"
      >
        {/* 头部 */}
        <div className="flex h-14 shrink-0 items-center gap-2.5 border-b border-border px-5">
          <Brush className="h-5 w-5 shrink-0 text-primary" />
          <h3 className="flex-1 text-[17px] font-bold text-foreground">
            主题工坊
          </h3>
          <span className="text-[12px] text-muted-foreground">实时预览</span>
          <button aria-label="关闭主题工坊" onClick={onClose} className={ICON_BTN}>
            <X className="h-5 w-5" />
          </button>
        </div>

        {/* 主体 */}
        <div className="flex-1 overflow-y-auto px-5 py-4">
          <div className="flex flex-col gap-[22px] pb-5">
            {/* 风格 */}
            <section>
              <div className="mb-2.5 flex flex-wrap items-center gap-x-2 gap-y-1.5">
                <h3 className={cn(SECTION_TITLE, "flex-1 min-w-max")}>风格</h3>
                <Scope local />
              </div>
              <div className="grid grid-cols-2 gap-2.5">
                {schemes.map((s) => {
                  const active = s.key === scheme;
                  const t = isDark ? s.tokens.dark : s.tokens.light;
                  const bg = `hsl(${t.background})`;
                  const surface = `hsl(${t.card})`;
                  const accentHsl = `hsl(${t.primary})`;
                  const accent2 = `hsl(${t.accent})`;
                  return (
                    <button
                      key={s.key}
                      onClick={() => setScheme(s.key)}
                      className={cn(
                        "rounded-[18px] border p-2 text-left transition-[transform,border-color] duration-200",
                        active
                          ? "border-primary"
                          : "border-border hover:-translate-y-[3px] hover:border-primary/50",
                      )}
                      style={
                        active
                          ? { boxShadow: "0 0 0 4px hsl(var(--primary) / 0.15)" }
                          : undefined
                      }
                    >
                      <span
                        className="relative grid h-[74px] grid-cols-[22%_1fr] gap-[5px] overflow-hidden rounded-lg p-[6px]"
                        style={{ background: bg }}
                      >
                        <span
                          className="relative block rounded-[4px]"
                          style={{ background: surface }}
                        />
                        <span className="relative grid grid-rows-[12px_1fr] gap-[5px]">
                          <span
                            className="block w-[55%] rounded-[4px]"
                            style={{
                              background: `linear-gradient(90deg, ${accentHsl}, ${accent2})`,
                            }}
                          />
                          <span className="grid grid-cols-2 gap-[5px]">
                            <span
                              className="block w-[60%] rounded-[4px]"
                              style={{
                                background: `linear-gradient(160deg, ${accentHsl}, ${accent2})`,
                              }}
                            />
                            <span
                              className="block rounded-[4px]"
                              style={{ background: surface }}
                            />
                          </span>
                        </span>
                      </span>
                      <span className="mt-2 block text-[13px] font-semibold text-foreground">
                        {s.name}
                      </span>
                    </button>
                  );
                })}
              </div>
            </section>

            {/* 主色 */}
            <section>
              <div className="mb-2.5 flex flex-wrap items-center gap-x-2 gap-y-1.5">
                <h3 className={cn(SECTION_TITLE, "flex-1 min-w-max")}>主色</h3>
                <Scope local={accent != null} />
                {accent != null && <Reset onClick={() => setAccent(null)} />}
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  aria-label="主色跟随主题"
                  title="跟随主题"
                  onClick={() => setAccent(null)}
                  className="flex h-[30px] w-[30px] items-center justify-center rounded-full text-[11px] font-bold text-white transition-transform hover:scale-[1.12]"
                  style={{
                    background:
                      "conic-gradient(hsl(var(--primary)), hsl(var(--accent)), hsl(var(--primary)))",
                    boxShadow:
                      accent == null
                        ? "0 0 0 2px hsl(var(--background)), 0 0 0 4px hsl(var(--primary))"
                        : "inset 0 0 0 1px hsl(var(--foreground) / 0.1)",
                  }}
                >
                  A
                </button>
                {ACCENT_SWATCHES.map((c) => {
                  const active = accent === c;
                  return (
                    <button
                      key={c}
                      aria-label={`主色 ${c}`}
                      onClick={() => setAccent(c)}
                      className="h-[30px] w-[30px] rounded-full transition-transform hover:scale-[1.12]"
                      style={{
                        backgroundColor: c,
                        boxShadow: active
                          ? `0 0 0 2px hsl(var(--background)), 0 0 0 4px ${c}`
                          : "inset 0 0 0 1px hsl(var(--foreground) / 0.1)",
                      }}
                    />
                  );
                })}
                <label
                  className="relative h-[30px] w-[30px] cursor-pointer overflow-hidden rounded-full transition-transform hover:scale-[1.12]"
                  title="自定义主色"
                  style={{
                    background:
                      "conic-gradient(from 90deg, #f43f5e, #f59e0b, #10b981, #0ea5e9, #8b5cf6, #f43f5e)",
                    boxShadow:
                      isCustomAccent && accent
                        ? `0 0 0 2px hsl(var(--background)), 0 0 0 4px ${accent}`
                        : "inset 0 0 0 1px hsl(var(--foreground) / 0.1)",
                  }}
                >
                  <input
                    type="color"
                    className="absolute inset-0 h-full w-full cursor-pointer opacity-0"
                    value={accent ?? "#7c3aed"}
                    onChange={(e) => setAccent(normalizeAccent(e.target.value))}
                  />
                </label>
              </div>
            </section>

            {/* 背景效果 */}
            <section>
              <div className="mb-2.5 flex flex-wrap items-center gap-x-2 gap-y-1.5">
                <h3 className={cn(SECTION_TITLE, "flex-1 min-w-max")}>背景效果</h3>
                <Scope local={current.background !== "theme"} />
                {current.background !== "theme" && (
                  <Reset onClick={() => setBackground("theme")} />
                )}
              </div>
              <div
                className="flex gap-1 overflow-x-auto rounded-full border border-border p-1"
                role="radiogroup"
                aria-label="背景效果"
              >
                {BACKGROUND_EFFECTS.map((b) => {
                  const active = current.background === b.value;
                  return (
                    <button
                      key={b.value}
                      role="radio"
                      aria-checked={active}
                      onClick={() => setBackground(b.value)}
                      className={cn(
                        "whitespace-nowrap rounded-full px-3 py-1.5 text-[12px] transition-colors",
                        active
                          ? "bg-primary font-medium text-primary-foreground"
                          : "text-muted-foreground hover:text-foreground",
                      )}
                    >
                      {b.label}
                    </button>
                  );
                })}
              </div>
            </section>

            {/* 圆角 */}
            <section>
              <div className="mb-2.5 flex flex-wrap items-center gap-x-2 gap-y-1.5">
                <h3 className={cn(SECTION_TITLE, "flex-1 min-w-max")}>圆角</h3>
                <Scope local={current.radius != null} />
                {current.radius != null && (
                  <Reset onClick={() => setRadius(null)} />
                )}
              </div>
              <div className="flex items-center gap-3.5 pl-1.5">
                <input
                  type="range"
                  min={RADIUS_MIN}
                  max={RADIUS_MAX}
                  step={1}
                  value={current.radius ?? 11}
                  onChange={(e) => setRadius(Number(e.target.value))}
                  className="flex-1 accent-[hsl(var(--primary))]"
                />
                <output className="w-11 shrink-0 text-right font-mono text-[12px] text-muted-foreground">
                  {`${current.radius ?? 11}px`}
                </output>
              </div>
            </section>

            {/* 面板材质 */}
            <section>
              <div className="flex items-center justify-between">
                <div>
                  <h3 className={SECTION_TITLE}>面板材质</h3>
                  <p className="text-[12px] text-muted-foreground">
                    磨砂玻璃 vs 实色平面
                  </p>
                </div>
                <button
                  role="switch"
                  aria-checked={isGlass}
                  onClick={() => setMaterial(isGlass ? "solid" : "glass")}
                  className={cn(
                    "relative h-6 w-11 shrink-0 rounded-full transition-colors",
                    isGlass ? "bg-primary" : "bg-muted",
                  )}
                >
                  <span
                    className={cn(
                      "absolute top-0.5 h-5 w-5 rounded-full bg-white shadow transition-all",
                      isGlass ? "left-[22px]" : "left-0.5",
                    )}
                  />
                </button>
              </div>
            </section>
          </div>
        </div>

        {/* 底部 */}
        <div className="flex shrink-0 flex-wrap items-center gap-2 border-t border-border px-5 py-3.5">
          <button
            onClick={exportJson}
            className="inline-flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-[12px] text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
          >
            <Download className="h-4 w-4" />
            导出
          </button>
          <button
            onClick={() => fileRef.current?.click()}
            className="inline-flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-[12px] text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
          >
            <Upload className="h-4 w-4" />
            导入
          </button>
          <button
            onClick={() => setAppearance(DEFAULT_APPEARANCE)}
            className="inline-flex items-center gap-1.5 rounded-md px-2.5 py-1.5 text-[12px] text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
          >
            <RotateCcw className="h-4 w-4" />
            恢复默认
          </button>
          <input
            ref={fileRef}
            type="file"
            accept="application/json,.json"
            className="hidden"
            onChange={onImportFile}
          />
          <span className="flex-1" />
          <button
            onClick={onClose}
            className="rounded-md bg-primary px-4 py-2 text-[13px] font-medium text-primary-foreground transition-colors hover:bg-primary/90"
          >
            完成
          </button>
        </div>
      </aside>
    </div>
  );
}
