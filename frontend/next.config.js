/** @type {import('next').NextConfig} */
// 后端 API 地址，默认指向本地 uvicorn 服务（无 .env 时也能启动）—— 按需求后端跑 3088
const API_URL = process.env.NEXT_PUBLIC_API_URL || 'http://127.0.0.1:3088';

const nextConfig = {
  reactStrictMode: true,
  // 构建产物目录：dev 用 .next，生产构建/启动用 .next-prod，NEXT_DIST_DIR 可显式改写。
  //
  // 为什么按 NODE_ENV 分而不是都用 .next：`next build` 会先清空 distDir，所以在 dev server
  // 开着的时候裸跑一次 npm run build，就把 dev 正在用的 .next 连带 webpack 缓存一起铲了
  // —— 症状是页面开始 500 / chunk 404，要重启 dev 才恢复。scripts/project.ps1 早就靠
  // NEXT_DIST_DIR=.next-prod 绕开这件事，这里把同一个约定挪到默认值上，裸跑也安全。
  // next build 与 next start 都由 Next CLI 置 NODE_ENV=production，一处改动两边一致。
  distDir: process.env.NEXT_DIST_DIR || (process.env.NODE_ENV === 'production' ? '.next-prod' : '.next'),

  async rewrites() {
    return [
      {
        source: '/api/:path*',
        destination: `${API_URL}/api/:path*`,
      },
      // Allure 静态报告（后端 main.py 把 reports_output/allure 挂到 /allure-reports）
      {
        source: '/allure-reports/:path*',
        destination: `${API_URL}/allure-reports/:path*`,
      },
      // HTML 报告（pytest-xhtml 执行期产物 + 非 pytest 路径的平台自绘兜底页，§3.14）。
      // 少了这条，记录页那个外链会打到 :3066 上直接 404 —— 报告文件只在后端磁盘上。
      {
        source: '/html-reports/:path*',
        destination: `${API_URL}/html-reports/:path*`,
      },
      // 性能压测报告（§3.15 · B1，后端把 reports_output/perf 挂到 /perf-reports）。
      {
        source: '/perf-reports/:path*',
        destination: `${API_URL}/perf-reports/:path*`,
      },
      {
        source: '/uploads/:path*',
        destination: `${API_URL}/uploads/:path*`,
      },
    ];
  },
};

module.exports = nextConfig;
