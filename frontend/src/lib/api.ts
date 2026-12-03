import axios from "axios";

/** Axios 实例：统一 baseURL、JWT 注入、错误处理。 */
export const getAccessToken = () =>
  typeof window === "undefined" ? null : localStorage.getItem("atp_token");

export const api = axios.create({
  baseURL: "/api/v1",
  timeout: 30000,
});

export function loginRedirectUrl(pathname: string, search: string): string {
  const next = `${pathname}${search}`;
  return `/login?next=${encodeURIComponent(next)}`;
}

api.interceptors.request.use((config) => {
  const token = getAccessToken();
  if (token && !config.headers.Authorization) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
});

/** 响应体长得像平台的错误结构吗（`{code, message, data}` / FastAPI 的 `{detail}`）。
 *  不像，就说明这个响应不是后端业务代码写出来的。 */
function envelopeLike(data: unknown): boolean {
  if (typeof data !== "object" || data === null) return false;
  return "message" in data || "detail" in data;
}

/** 探一次后端还在不在——不能走 api 实例（否则又落回本拦截器）。
 * 拿 /auth/me 配假令牌探：后端活着必回 401/403，没起则经 Next 代理变 500。「不是 5xx」＝活着。
 */
async function backendReachable(): Promise<boolean> {
  try {
    const res = await fetch("/api/v1/auth/me", {
      method: "GET",
      headers: { Authorization: "Bearer prism-liveness-probe" },
      cache: "no-store",
    });
    return res.status < 500;
  } catch {
    return false;
  }
}

/** 把「传输层坏了」翻成一句指得到层的人话；不是传输层问题就返回 null。
 *
 * 后端没起时 Next rewrite 代理把上游 ECONNREFUSED 变成 500 + 纯文本，不是平台的
 * {code, message, data}，于是登录页只能弹兜底「登录失败」、真因（后端没起）一个字都没有。
 * 后端起着但请求内部炸也曾同形，故不靠状态码猜层。§5.46 起兜底处理器会回结构化 500，
 * envelopeLike 为真即走 apiErrorMessage；探测仍留着兜住流式已发后炸、或兜底管不到的层。
 */
async function describeTransportFailure(error: {
  response?: { status?: number; data?: unknown };
  request?: unknown;
  code?: string;
  config?: { timeout?: number };
}): Promise<string | null> {
  if (typeof window === "undefined") return null;

  // 一、连响应都没拿到。要有 request——没有 request 的错误来自请求拦截器本身，不算传输层。
  if (!error.response) {
    if (!error.request) return null;
    if (error.code === "ECONNABORTED" || error.code === "ETIMEDOUT") {
      // 秒数从这次请求配置读：压测那类长操作会单独放宽超时，写死 30 秒会变假话。
      const sec = Math.round((error.config?.timeout ?? 30000) / 1000);
      return `请求超时：${sec} 秒内没有收到响应。后端可能卡住了，或这次操作确实比 ${sec} 秒长。`;
    }
    return "连不上服务：前端 dev server（3066）没在跑，或浏览器离线。";
  }

  // 二、5xx 且响应体不是平台的错误结构——与"代理连不上后端"同形，探一次才分得清层。
  const status = error.response.status ?? 0;
  if (status >= 500 && !envelopeLike(error.response.data)) {
    // 两种部署都要指得到：本机 logs/backend.error.log，容器在 docker logs（写死路径会让人排查走空）。
    return (await backendReachable())
      ? `后端内部错误（HTTP ${status}，且没有返回平台的错误结构）：这次请求在后端炸了。堆栈：本机看 logs/backend.error.log，容器部署用 docker compose logs backend。`
      : "后端服务连不上：3088 上没有活着的后端。本机开发用 backend/start.bat 启（日志 logs/backend.error.log）；容器部署用 docker compose ps 与 docker compose logs backend 看它为什么没起来。与账号密码无关。";
  }
  return null;
}

// 响应拦截：统一错误处理
api.interceptors.response.use(
  (response) => response.data,
  async (error) => {
    if (error.response?.status === 401 && typeof window !== "undefined") {
      localStorage.removeItem("atp_token");
      // 登录页上不许跳：href="/login" 在 /login 上是整页刷新，会把刚 setError 的提示冲掉。
      if (!window.location.pathname.startsWith("/login")) {
        window.location.href = loginRedirectUrl(
          window.location.pathname,
          window.location.search
        );
      }
    }
    const transport = await describeTransportFailure(error);
    if (transport) return Promise.reject(new Error(transport));
    return Promise.reject(error.response?.data ?? error);
  }
);

export default api;

/** 从被拒绝的请求里取出后端那句人话。
 * 拦截器 reject 的是后端响应体（{code, message, data}），不是 Error 实例；传输层坏时 reject 的是
 * new Error(人话)，走 value.message 同样取得到。调用方一律用本函数，别自己判 instanceof Error。
 */
export function apiErrorMessage(e: unknown, fallback = "未知错误"): string {
  if (typeof e === "object" && e !== null) {
    const value = e as {
      message?: unknown;
      detail?: unknown;
      data?: { message?: unknown; detail?: unknown };
    };
    for (const candidate of [
      value.message,
      value.detail,
      value.data?.message,
      value.data?.detail,
    ]) {
      if (typeof candidate === "string" && candidate.trim()) return candidate;
      if (Array.isArray(candidate) && candidate.length) {
        const first = candidate[0];
        if (typeof first === "string" && first.trim()) return first;
        if (first && typeof first === "object" && "msg" in first) {
          const msg = (first as { msg?: unknown }).msg;
          if (typeof msg === "string" && msg.trim()) return msg;
        }
      }
    }
  }
  return fallback;
}

export function safeNext(raw: string | null): string | null {
  if (!raw || !raw.startsWith("/") || raw.startsWith("//")) return null;
  const path = raw.split(/[?#]/, 1)[0];
  if (/[\\\t\r\n]/.test(path)) return null;
  const origin = "https://prism.invalid";
  let url: URL;
  try {
    url = new URL(raw, origin);
  } catch {
    return null;
  }
  if (url.origin !== origin || url.pathname.startsWith("//")) return null;
  return raw;
}

export function nextAfterOpeningLogin(
  current: string | null,
  target?: string | null
): string | null {
  return target === undefined ? current : safeNext(target);
}
