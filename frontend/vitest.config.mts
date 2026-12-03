import { resolve } from "node:path";
import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    environment: "node",
    include: ["src/**/*.test.{ts,tsx}"],
    clearMocks: true,
    restoreMocks: true,
  },
  // tsconfig 里是 `jsx: preserve`（交给 Next 处理），esbuild 拿到它会退回 classic 转换、
  // 生成裸的 `React.createElement` → 组件文件没 import React，测试里就是
  // `ReferenceError: React is not defined`。这里显式要 automatic：只影响测试转换，
  // 不动 Next 的构建（Next 用自己的编译器读同一份 tsconfig）。
  esbuild: { jsx: "automatic" },
  resolve: {
    alias: { "@": resolve(__dirname, "./src") },
  },
});
