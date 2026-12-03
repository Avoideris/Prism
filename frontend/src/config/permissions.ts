/** 可分配的权限点（模块:操作），以逗号分隔字符串存入后端 Role.permissions。
 *  角色管理页与菜单管理页共用此清单。 */
export interface PermissionPerm {
  key: string;
  label: string;
}
export interface PermissionGroup {
  module: string;
  perms: PermissionPerm[];
}

export const PERMISSION_GROUPS: PermissionGroup[] = [
  {
    module: "项目配置",
    perms: [
      { key: "project:read", label: "查看项目" },
      { key: "project:write", label: "编辑项目" },
      { key: "env:manage", label: "管理环境" },
      { key: "db:manage", label: "管理数据库" },
    ],
  },
  {
    module: "测试设计",
    perms: [
      { key: "api:manage", label: "接口管理" },
      { key: "case:manage", label: "用例管理" },
      { key: "suite:manage", label: "套件管理" },
    ],
  },
  {
    module: "测试执行",
    perms: [
      { key: "exec:run", label: "执行测试" },
      { key: "exec:view", label: "查看记录" },
      { key: "perf:run", label: "性能测试" },
    ],
  },
  {
    // §1.1b：AI 生态 + 通知 + 知识库此前"登录即可调用"（词表缺位）。
    // 这四个点是那三域的收口依据，与 seed.DEFAULT_MENUS 的 required_permission 一一对应。
    module: "AI 生态",
    perms: [
      // §3.3：ai:manage 拆成三点。老点保留为兼容别名——0042 迁移已给存量角色补齐三个新点，
      // 后端过渡期按"新点或旧点"双认；角色都改完后再摘掉这一行。
      { key: "ai:chat", label: "AI 对话" },
      { key: "ai:usage", label: "AI 用量查看" },
      { key: "llm:manage", label: "大模型配置管理" },
      { key: "mcp:manage", label: "MCP 服务管理" },
      { key: "mcp:use", label: "使用 MCP 工具" },
      { key: "ai:manage", label: "AI 生态（旧点·兼容）" },
      { key: "skill:manage", label: "Skills 管理" },
      { key: "kb:manage", label: "知识库管理" },
      { key: "notify:manage", label: "通知配置" },
    ],
  },
  {
    module: "系统管理",
    perms: [
      { key: "user:manage", label: "用户管理" },
      { key: "role:manage", label: "角色管理" },
      { key: "menu:read", label: "查看菜单" },
      { key: "menu:manage", label: "管理菜单" },
      // §1.12b：操作审计的读权限。审计里全是"谁改了权限 / 谁动了哪把钥匙"，
      // 读它本身就是受控动作，因此**不挂给任何默认角色**，由管理员显式勾。
      { key: "audit:view", label: "查看操作审计" },
    ],
  },
];

/** 扁平化的全部权限点，供菜单编辑器 required_permission 下拉。 */
export const ALL_PERMISSIONS: PermissionPerm[] = PERMISSION_GROUPS.flatMap(
  (g) => g.perms
);
