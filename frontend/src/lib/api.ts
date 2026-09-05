import axios from "axios";

/** Axios 实例：统一 baseURL、JWT 注入、错误处理。 */
export const api = axios.create({
  baseURL: "/api/v1",
  timeout: 30000,
});

// 请求拦截：注入 JWT
api.interceptors.request.use((config) => {
  if (typeof window !== "undefined") {
    const token = localStorage.getItem("atp_token");
    if (token) {
      config.headers.Authorization = `Bearer ${token}`;
    }
  }
  return config;
});

/** 响应体长得像平台的错误结构吗（`{code, message, data}` / FastAPI 的 `{detail}`）。
 *  不像，就说明这个响应不是后端业务代码写出来的。 */
function envelopeLike(data: unknown): boolean {
  if (typeof data !== "object" || data === null) return false;
  return "message" in data || "detail" in data;
}

/** 探一次后端还在不在——**不能走 api 实例**，否则又落回本拦截器里。
 *
 * 拿 `/auth/me` 配一个假令牌探：后端活着必回 401/403（鉴权判定本身就是活着的证据），
 * 后端没起则经 Next 代理同样变成 500。所以「不是 5xx」＝活着。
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
 * 后端进程没起时，浏览器拿到的**不是**网络错误。真机取证（2026-08-23，后端 22:02
 * 静默退出后复现）：Next 的 rewrite 代理把上游的 ECONNREFUSED 变成
 * `500 + 纯文本 "Internal Server Error"`——响应体是个字符串，不是平台的
 * `{code, message, data}`。于是登录页 `err instanceof Error` 判 false、只能弹兜底的
 * 「登录失败」：看上去就是账号密码不对，而真因（后端没起）一个字都没有。
 *
 * 后端**起着**、只是某个请求内部炸了，曾经也是同一形状（那时仓里没注册通用
 * Exception 处理器，Starlette 默认就回纯文本 500），两者同形所以不许靠状态码猜层。
 * §5.46 起后端补了兜底处理器：请求内部炸了会回 `{code:500, message:"…（异常类名）…"}`，
 * 于是 `envelopeLike` 为真、直接走 `apiErrorMessage` 显示后端那句话，探测这条路不再经过。
 * 探测仍留着：响应已经开始发（流式）之后炸、或异常发生在兜底处理器管不到的层
 * （ASGI 中间件外侧、uvicorn 自身），拿到的还是纯文本 500，那时仍要分清是哪一层。
 */
async function describeTransportFailure(error: {
  response?: { status?: number; data?: unknown };
  request?: unknown;
  code?: string;
  config?: { timeout?: number };
}): Promise<string | null> {
  if (typeof window === "undefined") return null;

  // 一、连响应都没拿到。注意要有 request——没有 request 的错误来自请求拦截器本身，
  //     那不是传输层问题，不能冒充成"连不上"。
  if (!error.response) {
    if (!error.request) return null;
    if (error.code === "ECONNABORTED" || error.code === "ETIMEDOUT") {
      // 秒数必须从这次请求的配置里读：压测那类长操作会按时长单独放宽超时
      // （见 hooks.runPerf），写死"30 秒"就会在那些请求上变成假话。
      const sec = Math.round((error.config?.timeout ?? 30000) / 1000);
      return `请求超时：${sec} 秒内没有收到响应。后端可能卡住了，或这次操作确实比 ${sec} 秒长。`;
    }
    return "连不上服务：前端 dev server（3066）没在跑，或浏览器离线。";
  }

  // 二、5xx 且响应体不是平台的错误结构——与"代理连不上后端"同形，探一次才分得清层。
  const status = error.response.status ?? 0;
  if (status >= 500 && !envelopeLike(error.response.data)) {
    // 两种部署都要指得到：本机是 uvicorn + start.bat + logs/backend.error.log，
    // 容器里后端在 compose 内网（backend:3088）、日志只在 docker logs 里，
    // 写死 127.0.0.1 和 start.bat 会让服务器上的人照着排查一路走空。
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
      // 登录页上不许跳：`href = "/login"` 在 /login 上是整页刷新，会把刚 setError 的
      // 那句「用户名或密码错误」连同表单一起冲掉——密码打错的人只看到页面闪一下、
      // 一个字的提示都没有，于是以为是平台坏了。
      if (!window.location.pathname.startsWith("/login")) {
        window.location.href = "/login";
      }
    }
    const transport = await describeTransportFailure(error);
    if (transport) return Promise.reject(new Error(transport));
    return Promise.reject(error.response?.data ?? error);
  }
);

export default api;

/** 从被拒绝的请求里取出后端那句人话。
 *
 * 响应拦截器 reject 的是**后端响应体**（`{code, message, data}`），不是 Error 实例，
 * 所以 `e instanceof Error ? e.message : "未知错误"` 这种写法会把后端写好的原因
 * （如"维度不一致，请先重新向量化"）整条丢掉、只弹一句"未知错误"。
 *
 * 例外是传输层坏了的那几种（后端没起 / 超时 / 5xx 非平台结构）：那时 reject 的是
 * `new Error(那句人话)`，走 `value.message` 这条同样取得到——见
 * `describeTransportFailure`。所以调用方一律用本函数，别自己判 `instanceof Error`。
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
