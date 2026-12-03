/** 平台导航默认结构（@deprecated 兜底 + 后端 seed 镜像）。
 *
 * 当后端 /system/menus/my-menu 返回空（尚未 seed 或不可达）时，Sidebar/Topbar 以此兜底，
 * 保证开发期首屏不空白。图标用 Lucide 名字符串，结构等同后端 seed 默认菜单。
 * 菜单结构正式来源是 DB；如需长期改菜单请走「系统管理 → 菜单管理」。
 */
/** 兜底用宽松节点（id 可选，因为是静态字面量）。 */
export interface NavFallbackItem {
  id?: number;
  parent_id?: number | null;
  title: string;
  path?: string | null;
  page_key?: string | null;
  icon?: string | null;
  sort_order?: number;
  required_permission?: string | null;
  is_visible?: boolean;
  children?: NavFallbackItem[];
}

export const navigation: NavFallbackItem[] = [
  {
    title: "数据总览",
    path: "/dashboard",
    page_key: "dashboard",
    icon: "LayoutDashboard",
    sort_order: 0,
  },
  {
    title: "项目配置",
    icon: "FolderKanban",
    sort_order: 10,
    children: [
      { title: "项目管理", path: "/project/list", page_key: "project.list", required_permission: "project:read", sort_order: 0 },
      { title: "环境管理", path: "/project/environments", page_key: "project.environments", required_permission: "env:manage", sort_order: 10 },
      { title: "数据管理", path: "/project/data", page_key: "project.data", sort_order: 20 },
      { title: "数据库连接", path: "/project/databases", page_key: "project.databases", required_permission: "db:manage", sort_order: 30 },
      { title: "SQL 分析", path: "/project/sql-analysis", page_key: "project.sql-analysis", required_permission: "db:manage", sort_order: 40 },
    ],
  },
  {
    title: "测试设计",
    icon: "FlaskConical",
    sort_order: 20,
    children: [
      { title: "接口管理", path: "/design/apis", page_key: "design.apis", required_permission: "api:manage", sort_order: 0 },
      { title: "元素管理", path: "/design/elements", page_key: "design.elements", sort_order: 10 },
      { title: "用例管理", path: "/design/cases", page_key: "design.cases", required_permission: "case:manage", sort_order: 20 },
      { title: "用例套件", path: "/design/suites", page_key: "design.suites", required_permission: "suite:manage", sort_order: 30 },
      { title: "AI 测试工坊", path: "/design/ai-testing", page_key: "design.ai-testing", required_permission: "case:manage", sort_order: 40 },
    ],
  },
  {
    title: "AI 生态",
    icon: "Bot",
    sort_order: 30,
    children: [
      { title: "AI 对话", path: "/ai/chat", page_key: "ai.chat", required_permission: "ai:chat", sort_order: 0 },
      { title: "Skills 市场", path: "/ai/skills-market", page_key: "ai.skills-market", required_permission: "skill:manage", sort_order: 10 },
      { title: "Skills 产物库", path: "/ai/skills-artifacts", page_key: "ai.skills-artifacts", required_permission: "skill:manage", sort_order: 20 },
      { title: "知识库管理", path: "/ai/knowledge", page_key: "ai.knowledge", required_permission: "kb:manage", sort_order: 30 },
      // 用量计量不再单独占菜单：入口挪进 Skills 市场的「大模型配置」页签（用量统计按钮弹窗）。
      // 路由 /ai/usage 仍保留可直接访问，只是不在侧边栏列出。
    ],
  },
  {
    title: "测试执行",
    icon: "PlayCircle",
    sort_order: 40,
    children: [
      { title: "执行记录", path: "/execution/records", page_key: "execution.records", required_permission: "exec:view", sort_order: 0 },
      { title: "性能测试", path: "/execution/performance", page_key: "execution.performance", required_permission: "perf:run", sort_order: 10 },
      // 压测机群：读 /perf/agents，权限点与「性能测试」同一个（后端 require_permission("perf:run")）。
      { title: "压测机群", path: "/execution/performance/agents", page_key: "execution.performance.agents", required_permission: "perf:run", sort_order: 15 },
      { title: "报告管理", path: "/execution/reports", page_key: "execution.reports", sort_order: 20 },
      { title: "CI 触发", path: "/execution/ci", page_key: "execution.ci", sort_order: 30 },
      { title: "定时任务", path: "/execution/schedules", page_key: "execution.schedules", sort_order: 40 },
      { title: "通知配置", path: "/execution/notifications", page_key: "execution.notifications", required_permission: "notify:manage", sort_order: 50 },
    ],
  },
  {
    title: "系统管理",
    icon: "Settings",
    sort_order: 50,
    children: [
      { title: "用户管理", path: "/system/users", page_key: "system.users", required_permission: "user:manage", sort_order: 0 },
      { title: "部门管理", path: "/system/departments", page_key: "system.departments", required_permission: "user:manage", sort_order: 5 },
      { title: "角色管理", path: "/system/roles", page_key: "system.roles", required_permission: "role:manage", sort_order: 10 },
      { title: "菜单管理", path: "/system/menus", page_key: "system.menus", required_permission: "menu:read", sort_order: 20 },
      { title: "操作审计", path: "/system/audit", page_key: "system.audit", required_permission: "audit:view", sort_order: 30 },
    ],
  },
];
