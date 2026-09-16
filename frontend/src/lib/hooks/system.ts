// 从 lib/hooks.ts 拆分（2026-09-06）：系统管理：用户 / 角色 / 菜单。
import { mutate } from "swr";
import api from "../api";
import { useApi } from "../swr";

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
export interface SysRole {
  id: number;
  name: string;
  code: string;
  description: string | null;
  permissions: string | null;
}

export function useRoles() {
  return useApi<SysRole[]>("/system/roles");
}

export async function createRole(data: {
  name: string;
  code: string;
  description?: string;
  permissions?: string;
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

