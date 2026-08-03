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
    module: "系统管理",
    perms: [
      { key: "user:manage", label: "用户管理" },
      { key: "role:manage", label: "角色管理" },
      { key: "menu:read", label: "查看菜单" },
      { key: "menu:manage", label: "管理菜单" },
    ],
  },
];

/** 扁平化的全部权限点，供菜单编辑器 required_permission 下拉。 */
export const ALL_PERMISSIONS: PermissionPerm[] = PERMISSION_GROUPS.flatMap(
  (g) => g.perms
);
