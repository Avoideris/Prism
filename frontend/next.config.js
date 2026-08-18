/** @type {import('next').NextConfig} */
// 后端 API 地址，默认指向本地 uvicorn 服务（无 .env 时也能启动）—— 按需求后端跑 3088
const API_URL = process.env.NEXT_PUBLIC_API_URL || 'http://127.0.0.1:3088';

const nextConfig = {
  reactStrictMode: true,
  // 构建产物目录可用环境变量改写：dev server 占着 .next 时，
  // 用 NEXT_DIST_DIR=.next-prod 起生产构建/第二个 dev 实例，互不踩踏。
  distDir: process.env.NEXT_DIST_DIR || '.next',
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
      {
        source: '/uploads/:path*',
        destination: `${API_URL}/uploads/:path*`,
      },
    ];
  },
};

module.exports = nextConfig;
