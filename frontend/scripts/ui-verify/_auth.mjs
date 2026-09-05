/**
 * 取证脚本共用的登录态注入。
 *
 * 为什么要真登录（这条踩过两次）：后端在跑时，假 token 会在首个请求上拿到 401，
 * axios 拦截器随即清 token 并跳 `/login`。于是「断言内页 DOM」的脚本在 evaluate
 * 那一刻页面已经导航走了，症状是**指标卡 0 张 / StatusBadge 找不到 / 分档按钮没有**
 * —— 看着像 UI 回退，其实是登录态被自己踢掉了。
 * `_verify_p0.mjs` 早先单独修过一次，其余脚本没跟上；本文件把它抽出来共用，
 * 免得下一轮再从「UI 坏了」开始查。
 *
 * 后端没起时退回假 token：纯样式断言不需要真数据，照样能验（此时也不会有 401）。
 *
 * 反过来还有一条：**登录页必须匿名截图**。`useAuth.hydrate()` 只读 localStorage、
 * 不跟后端校验，所以 localStorage 里只要有 token，`/login` 就会自己 replace 到
 * `/dashboard` —— 带着 token 去截「登录页」，截到的是总览页。用 seedScript({anonymous:true})。
 */
const API = "http://127.0.0.1:3088/api/v1";

export const TOKEN_KEY = "atp_token";
export const USER_KEY = "atp_user";

const FAKE_TOKEN = "fake-dev-token";
const FAKE_USER = {
  id: 1,
  username: "admin",
  nickname: "Admin",
  roles: [],
  permissions: ["*"],
};

/** 真登录拿 token；后端没起就退回假 token（不抛错，取证脚本不该因此中断）。 */
export async function realToken(username = "admin", password = "admin123") {
  try {
    const res = await fetch(`${API}/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    if (res.ok) {
      const body = await res.json();
      if (body?.access_token) return body.access_token;
    }
  } catch {
    /* 后端没起 */
  }
  return FAKE_TOKEN;
}

/**
 * 生成 addInitScript 用的种子脚本。
 *
 * 主题三维走 localStorage 而不是页面内点击：这是 `layout.tsx` 防闪脚本的同一入口，
 * 因此截到的就是首屏真实态，而不是 hydration 之后被 JS 改出来的样子。
 *
 * @param {object} opts
 * @param {string} [opts.token]      登录 token（由 realToken() 取）
 * @param {string} [opts.theme]      light / dark
 * @param {string} [opts.material]   solid / glass
 * @param {string} [opts.scheme]     配色 key
 * @param {boolean} [opts.anonymous] true = 清掉登录态（登录页专用）
 */
export function seedScript(opts = {}) {
  const { token, theme, material, scheme, anonymous } = opts;
  const lines = [];
  if (anonymous) {
    lines.push(`localStorage.removeItem(${JSON.stringify(TOKEN_KEY)});`);
    lines.push(`localStorage.removeItem(${JSON.stringify(USER_KEY)});`);
  } else if (token) {
    lines.push(`localStorage.setItem(${JSON.stringify(TOKEN_KEY)},${JSON.stringify(token)});`);
    lines.push(`localStorage.setItem(${JSON.stringify(USER_KEY)},${JSON.stringify(JSON.stringify(FAKE_USER))});`);
  }
  if (theme) lines.push(`localStorage.setItem('theme',${JSON.stringify(theme)});`);
  if (material) {
    lines.push(`localStorage.setItem('material',${JSON.stringify(material)});`);
    // material-touched=1 是必需的：不置位时算「用户没手动改过材质」，切配色会按色板的
    // defaultMaterial 覆盖，solid 档会被 frost 拉回 glass，矩阵就退化成一半。
    lines.push(`localStorage.setItem('material-touched','1');`);
  }
  if (scheme) lines.push(`localStorage.setItem('color-scheme',${JSON.stringify(scheme)});`);
  return `(function(){try{${lines.join("")}}catch(e){}})();`;
}
