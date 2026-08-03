"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/lib/auth";
import { Input } from "@/components/ui";

export default function LoginPage() {
  const router = useRouter();
  const { login, token, ready } = useAuth();
  // 不预填凭据：登录页对未认证访问者公开，预填等于把账号密码摆在门口。
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (ready && token) router.replace("/dashboard");
  }, [ready, token, router]);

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
    <div className="flex min-h-screen flex-col items-center justify-center bg-background px-6">
      <div className="w-full max-w-sm">
        {/* 品牌 —— 墨色实心方块，标题 + caption，下方发丝分隔 */}
        <div className="mb-12 space-y-3">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-md bg-foreground text-body font-semibold text-background">
              A
            </div>
            <div className="leading-tight">
              <div className="text-body font-semibold text-foreground">ATP 测试平台</div>
              <div className="text-caption text-muted-foreground">AutoTest Platform</div>
            </div>
          </div>
        </div>

        <div className="mb-10 border-y border-border py-12 lg:py-14">
          <h1 className="text-title tracking-tight text-foreground">登录</h1>
          <p className="mt-1.5 text-small text-muted-foreground">
            进入你的 API 自动化测试工作台
          </p>
        </div>

        <form onSubmit={handleSubmit} className="space-y-5">
          <div className="space-y-1.5">
            <label className="block text-small font-medium text-foreground">用户名</label>
            <Input
              type="text"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              className="w-full"
              required
            />
          </div>

          <div className="space-y-1.5">
            <label className="block text-small font-medium text-foreground">密码</label>
            <Input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="w-full"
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
            className="h-10 w-full rounded-md bg-primary text-body font-medium text-primary-foreground transition-colors hover:bg-primary/90 disabled:pointer-events-none disabled:opacity-40"
          >
            {loading ? "登录中…" : "登录"}
          </button>
        </form>
      </div>
    </div>
  );
}
