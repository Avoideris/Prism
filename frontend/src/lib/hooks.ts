"use client";

import { mutate } from "swr";
export { mutate };

// 数据层 hooks 集线器（2026-09-06 由单文件拆分为域目录，仅再导出，
// 全站 `from "@/lib/hooks"` 的引用路径保持不变）。
export * from "./hooks/types";
export * from "./hooks/project";
export * from "./hooks/design";
export * from "./hooks/dashboard";
export * from "./hooks/system";
export * from "./hooks/execution";
export * from "./hooks/ai";
export * from "./hooks/reports";
export * from "./hooks/notify";
export * from "./hooks/perf";
export * from "./hooks/knowledge";
export * from "./hooks/skills";
export * from "./hooks/notifications";
export * from "./hooks/audit";
export * from "./hooks/aiUsage";
export * from "./hooks/aiTesting";
export * from "./hooks/urlFilters";
export * from "./hooks/_shared";
