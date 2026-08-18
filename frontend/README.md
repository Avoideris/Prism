# AutoTest Platform (ATP) 前端

Next.js 14 + React 18 + TypeScript + Tailwind CSS

---

## 技术栈

| 组件 | 版本 | 用途 |
|------|------|------|
| Next.js | 14.2+ | React 框架（App Router） |
| React | 18.3+ | UI 库 |
| TypeScript | 5.4+ | 类型安全 |
| Tailwind CSS | 3.4+ | 原子化 CSS |
| Axios | 1.6+ | HTTP 客户端 |
| Recharts | 2.12+ | 图表库 |
| Monaco Editor | 0.47+ | 代码编辑器 |
| Radix UI | - | 无样式组件库 |

---

## 快速开始

### 1. 安装依赖

```bash
npm install
# 或
yarn install
```

### 2. 配置环境

```bash
cp .env.example .env
# 编辑 .env，填写后端 API 地址
```

`.env` 内容：
```bash
NEXT_PUBLIC_API_URL=http://localhost:3088
```

### 3. 启动开发服务器

```bash
npm run dev
```

访问：http://localhost:3066

---

## 项目结构

```
frontend/
├── src/
│   ├── app/                 # Next.js App Router
│   │   ├── (main)/          # 主应用路由组（带侧边栏布局）
│   │   │   ├── layout.tsx   # 共享布局（AppShell）
│   │   │   ├── dashboard/   # 数据总览
│   │   │   ├── ai/          # AI 生态
│   │   │   │   └── chat/    # AI 对话
│   │   │   ├── project/     # 项目配置
│   │   │   │   └── list/    # 项目列表
│   │   │   ├── design/      # 测试设计
│   │   │   │   ├── apis/    # 接口管理
│   │   │   │   └── cases/   # 用例管理
│   │   │   ├── execution/   # 测试执行
│   │   │   └── system/      # 系统管理
│   │   ├── layout.tsx       # 全局布局
│   │   └── globals.css      # 全局样式
│   ├── components/
│   │   ├── layout/          # 布局组件
│   │   │   ├── AppShell.tsx
│   │   │   ├── Sidebar.tsx
│   │   │   └── Topbar.tsx
│   │   └── ui/              # 通用 UI 组件
│   │       └── index.tsx    # Button / PageHeader / EmptyState
│   ├── lib/
│   │   ├── api.ts           # Axios 实例 + 拦截器
│   │   └── utils.ts         # 工具函数（cn 等）
│   └── config/
│       └── navigation.ts    # 侧边栏导航配置
├── public/
├── tailwind.config.ts
├── tsconfig.json
├── next.config.js
└── package.json
```

---

## 核心功能

### 全局布局
- 左侧可折叠导航栏（220px / 64px）
- 顶部搜索栏 + 通知 + 用户菜单
- 6 大模块二级菜单（数据总览、AI 生态、项目配置、测试设计、测试执行、系统管理）

### 已实现页面
- **Dashboard**：指标卡 + 执行趋势图（Recharts）+ 用例分布饼图 + 最近执行记录
- **项目列表**：卡片式展示 + 搜索 + 新建
- **接口管理**：左侧树 + 右侧列表/详情 + 导入按钮
- **用例管理**：ApiFox 风格 Tab 编辑器（请求/断言/提取器/前置条件/后置）
- **AI 对话**：DeepSeek 风格暗色对话框 + 附件上传 + 引用 Skills/知识库

### API 集成
- Axios 实例统一配置（`/lib/api.ts`）
- JWT 自动注入（请求拦截器）
- 401 自动跳转登录（响应拦截器）

---

## 开发指南

### 添加新页面

1. 在 `src/app/(main)/` 下创建路由目录，如 `execution/records/`
2. 创建 `page.tsx`：

```tsx
"use client";
import { PageHeader, Button } from "@/components/ui";

export default function RecordsPage() {
  return (
    <div className="space-y-4">
      <PageHeader title="执行记录" actions={<Button>新建</Button>} />
      {/* 页面内容 */}
    </div>
  );
}
```

### API 调用示例

```tsx
import api from "@/lib/api";

// GET 请求
const { data } = await api.get("/projects");

// POST 请求
await api.post("/auth/login", { username: "admin", password: "123" });

// 响应拦截已处理，data 直接是后端返回的 { code, message, data }
```

### 样式规范
- 优先使用 Tailwind 原子类
- 间距：`gap-2` (8px) / `gap-4` (16px) / `gap-6` (24px)
- 圆角：`rounded-md` (6px) / `rounded-xl` (12px)
- 颜色：`text-slate-*` / `bg-indigo-*` / `border-slate-200`

---

## 构建与部署

### 运行测试

```bash
npm test              # 运行 Vitest 单元测试
npm run test:watch    # 开发时监听测试
```

UI 验收需要先启动 3066 端口的前端和 3088 端口的后端：

```bash
npm run ui:verify
```

### 构建生产版本

```bash
npm run build
npm run start
```

### Docker 部署

```dockerfile
FROM node:20-alpine AS builder
WORKDIR /app
COPY package*.json ./
RUN npm ci
COPY . .
RUN npm run build

FROM node:20-alpine
WORKDIR /app
COPY --from=builder /app/.next ./.next
COPY --from=builder /app/node_modules ./node_modules
COPY --from=builder /app/package.json ./
EXPOSE 3066
CMD ["npm", "start"]
```

### 环境变量（生产）

```bash
NEXT_PUBLIC_API_URL=https://api.example.com
NODE_ENV=production
```

---

## UI 设计系统

参考 `docs/ui/UI设计文档.md`：
- 主色：Indigo (2563EB)
- 语义色：Green (通过) / Red (失败) / Orange (告警) / Blue (运行中)
- 字体：Inter / PingFang SC
- 间距刻度：4 / 8 / 12 / 16 / 24 / 32 / 48

---

## 贡献指南

1. 遵循 TypeScript 严格模式
2. 组件使用 `"use client"` 指令（客户端交互）
3. 服务端组件用于数据预取（默认）
4. 提交前运行 `npm test`、`npm run lint` 和 `npm run type-check`

---

## 许可证

MIT
