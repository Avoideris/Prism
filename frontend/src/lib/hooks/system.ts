// 从 lib/hooks.ts 拆分（2026-09-06）：系统管理：部门 / 用户 / 角色 / 菜单。
import { mutate } from "swr";
import api from "../api";
import { useApi } from "../swr";

// ==================== 部门（0043） ====================
/** 部门：只有 name / description / sort_order —— 库里**没有** code 列，别按角色那套加。 */
export interface SysDepartment {
  id: number;
  name: string;
  description: string | null;
  sort_order: number;
}

/** 部门列表：登录即可读（用户 / 项目表单要靠它做下拉，不该再卡权限点）。 */
export function useDepartments() {
  return useApi<SysDepartment[]>("/system/departments");
}

export async function createDepartment(data: {
  name: string;
  description?: string;
  sort_order?: number;
}) {
  await api.post("/system/departments", data);
  await mutate((k) => typeof k === "string" && k.startsWith("/system/departments"));
}

export async function updateDepartment(id: number, data: Record<string, unknown>) {
  await api.put(`/system/departments/${id}`, data);
  await mutate((k) => typeof k === "string" && k.startsWith("/system/departments"));
}

/** 删除部门。后端语义是**先把该部门下 users/projects 的 department_id 置 NULL，再删部门**
 *  （不级联删人、不级联删项目），所以部门、用户、项目三个列表都要失效：
 *  只刷部门列表的话，用户列表里还挂着已删部门的 id、项目卡片上也还显示旧部门名。 */
export async function deleteDepartment(id: number) {
  await api.delete(`/system/departments/${id}`);
  await mutate((k) => typeof k === "string" && k.startsWith("/system/departments"));
  await mutate((k) => typeof k === "string" && k.startsWith("/system/users"));
  await mutate("/projects");
}

// ==================== 用户 ====================
export interface RoleBrief {
  id: number;
  name: string;
  code: string;
  permissions: string | null;
}

export interface SysUser {
  id: number;
  username: string;
  email: string;
  nickname: string | null;
  is_active: boolean;
  is_superuser: boolean;
  /** 归属部门；null = 未分配（公共可见）。老库/老接口缺字段时为 undefined，一律按未分配处理。 */
  department_id: number | null;
  roles: RoleBrief[];
}

export function useUsers(keyword?: string) {
  return useApi<SysUser[]>(`/system/users${keyword ? `?keyword=${encodeURIComponent(keyword)}` : ""}`);
}

export async function createUser(data: {
  username: string;
  email: string;
  password: string;
  nickname?: string;
  /** 归属部门；不传 = 未分配（null）。 */
  department_id?: number | null;
}): Promise<SysUser> {
  const res = (await api.post("/system/users", data)) as SysUser;
  await mutate((k) => typeof k === "string" && k.startsWith("/system/users"));
  return res;
}

export async function updateUser(id: number, data: Record<string, unknown>) {
  await api.put(`/system/users/${id}`, data);
  await mutate((k) => typeof k === "string" && k.startsWith("/system/users"));
}

export async function deleteUser(id: number) {
  await api.delete(`/system/users/${id}`);
  await mutate((k) => typeof k === "string" && k.startsWith("/system/users"));
}

/** 覆盖式设置用户角色（RBAC 闭环：后端 PUT /system/users/{id}/roles 已就绪）。 */
export async function setUserRoles(userId: number, roleIds: number[]) {
  await api.put(`/system/users/${userId}/roles`, { role_ids: roleIds });
  await mutate((k) => typeof k === "string" && k.startsWith("/system/users"));
}

// ==================== 角色 ====================

/** 数据域（0044）：角色能在**列表**上看到哪些项目。
 *  语义（后端 app/core/scope.py 为唯一判据，此处仅用于渲染下拉）：
 *    all          全量
 *    dept         本部门（**不含**未分配部门的公共项目 —— 有意的收窄）
 *    dept_and_sub 本部门及下级（本期无部门树，后端退化为 dept）
 *    self         仅本人创建
 *    custom       指定部门（配合 dept_ids）
 *  null = 存量角色未设置，后端读端兜底为 self（最保守）。 */
export type DataScope = "all" | "dept" | "dept_and_sub" | "self" | "custom";

export const DATA_SCOPE_OPTIONS: { value: DataScope; label: string; hint: string }[] = [
  { value: "all", label: "全量", hint: "不过滤，可见所有项目" },
  { value: "dept", label: "本部门", hint: "仅本部门项目（不含未分配部门的公共项目）" },
  { value: "dept_and_sub", label: "本部门及下级", hint: "本部门及其下级部门（当前等价本部门）" },
  { value: "self", label: "仅本人", hint: "只看自己创建的项目" },
  { value: "custom", label: "指定部门", hint: "只选中的部门可见" },
];

export interface SysRole {
  id: number;
  name: string;
  code: string;
  description: string | null;
  permissions: string | null;
  /** 数据域；null = 存量角色未设置（后端按 self 处理）。 */
  data_scope: string | null;
  /** data_scope=custom 时的部门白名单，JSON 数组文本（如 "[1,3]"）。 */
  dept_ids: string | null;
}

export function useRoles() {
  return useApi<SysRole[]>("/system/roles");
}

export async function createRole(data: {
  name: string;
  code: string;
  description?: string;
  permissions?: string;
  /** 数据域（0044）。不传则后端存 NULL → 读端兜底 self。 */
  data_scope?: DataScope;
  /** 仅 custom 有意义；其余取值后端会置空。 */
  dept_ids?: number[];
}) {
  await api.post("/system/roles", data);
  await mutate("/system/roles");
}

export async function updateRole(id: number, data: Record<string, unknown>) {
  await api.put(`/system/roles/${id}`, data);
  await mutate("/system/roles");
}

export async function deleteRole(id: number) {
  await api.delete(`/system/roles/${id}`);
  await mutate("/system/roles");
}

// ==================== 菜单（动态导航树） ====================
export interface MenuNode {
  id: number;
  parent_id: number | null;
  title: string;
  path: string | null;
  page_key: string | null;
  icon: string | null;
  sort_order: number;
  required_permission: string | null;
  is_visible: boolean;
  children?: MenuNode[];
}

/** 管理员菜单树（全量，含不可见/无权限项，带 children 嵌套）。 */
export function useMenus() {
  return useApi<MenuNode[]>("/system/menus");
}
/** 当前用户可见菜单树（后端已按 is_visible + RBAC 权限过滤，组内全空则剔除组）。Sidebar/Topbar 用。 */
export function useMyMenu() {
  return useApi<MenuNode[]>("/system/menus/my-menu");
}

/** 上传上限（后端 `settings.MAX_UPLOAD_SIZE_MB` 的读出值）。
 *
 * 前端**不许**自己写死这个数：后端调高上限时前端仍会拦住用户，那是功能性错误。
 * 四个上传入口（AI 对话 / 知识库 / 技能产物 / 技能包）共用这一个值。
 */
export interface UploadLimits {
  max_upload_size_mb: number;
  max_upload_size_bytes: number;
}

export function useUploadLimits() {
  return useApi<UploadLimits>("/system/upload-limits");
}

export async function createMenu(data: {
  parent_id?: number | null;
  title: string;
  path?: string;
  page_key?: string;
  icon?: string;
  sort_order?: number;
  required_permission?: string;
  is_visible?: boolean;
}) {
  await api.post("/system/menus", data);
  await mutate("/system/menus");
  await mutate("/system/menus/my-menu");
}

export async function updateMenu(id: number, data: Record<string, unknown>) {
  await api.put(`/system/menus/${id}`, data);
  await mutate("/system/menus");
  await mutate("/system/menus/my-menu");
}

export async function deleteMenu(id: number) {
  await api.delete(`/system/menus/${id}`);
  await mutate("/system/menus");
  await mutate("/system/menus/my-menu");
}

export async function moveMenu(
  id: number,
  direction: "up" | "down" | "to_child" | "to_root"
) {
  await api.patch(`/system/menus/${id}/move`, { direction });
  await mutate("/system/menus");
  await mutate("/system/menus/my-menu");
}

