"use client";

import { create } from "zustand";
import api from "./api";

const TOKEN_KEY = "atp_token";
const USER_KEY = "atp_user";

export interface AuthRoleBrief {
  id: number;
  code: string;
  permissions: string | null;
}

export interface AuthUser {
  id: number;
  username: string;
  email: string;
  nickname?: string | null;
  is_superuser?: boolean;
  /** 所绑角色（含各角色 permissions 逗号分隔串），便于未来按钮级权限判定。 */
  roles?: AuthRoleBrief[];
  /** 拍平后的权限并集，供 hasPerm 用，无需再发请求。 */
  permissions?: string[];
}

interface AuthState {
  token: string | null;
  user: AuthUser | null;
  ready: boolean;
  /** 从 localStorage 恢复会话（客户端挂载后调用）。 */
  hydrate: () => void;
  login: (username: string, password: string) => Promise<void>;
  logout: () => void;
}

/** 判断当前用户是否具备某权限（superuser 直通）。 */
export function hasPerm(user: AuthUser | null, perm: string): boolean {
  if (!user) return false;
  if (user.is_superuser) return true;
  return !!user.permissions?.includes(perm);
}

/**
 * 修改自己的密码 —— 必须带上原密码，后端拿去跟库里的哈希比对。
 *
 * 放这里而不是 hooks 里：它不是 SWR 数据查询，改完也不需要重取任何列表。
 * 成功之后由调用方主动登出，清理本地会话。
 */
export async function changePassword(oldPassword: string, newPassword: string) {
  await api.post("/auth/change-password", {
    old_password: oldPassword,
    new_password: newPassword,
  });
}

/** 把角色的逗号分隔 permissions 拍平成权限并集。 */
function flattenPermissions(roles?: AuthRoleBrief[] | null): string[] {
  if (!roles) return [];
  const set = new Set<string>();
  for (const r of roles) {
    for (const p of (r.permissions ?? "").split(",")) {
      const t = p.trim();
      if (t) set.add(t);
    }
  }
  return [...set];
}

export const useAuth = create<AuthState>((set) => ({
  token: null,
  user: null,
  ready: false,

  hydrate: () => {
    if (typeof window === "undefined") return;
    const token = localStorage.getItem(TOKEN_KEY);
    const userRaw = localStorage.getItem(USER_KEY);
    let user: AuthUser | null = null;
    if (userRaw) {
      try {
        user = JSON.parse(userRaw) as AuthUser;
      } catch {
        localStorage.removeItem(USER_KEY);
      }
    }
    if (user && !user.permissions) user.permissions = flattenPermissions(user.roles);
    set({ token, user, ready: true });
  },

  login: async (username, password) => {
    // 登录返回裸 { access_token }
    const res = (await api.post("/auth/login", { username, password })) as {
      access_token: string;
    };
    const token = res.access_token;

    // 拉取当前用户信息（后端 /auth/me 返回完整 UserOut 含 roles[].permissions）
    const me = (await api.get("/auth/me", {
      headers: { Authorization: `Bearer ${token}` },
    })) as AuthUser;
    me.permissions = flattenPermissions(me.roles);
    localStorage.setItem(TOKEN_KEY, token);
    localStorage.setItem(USER_KEY, JSON.stringify(me));
    set({ token, user: me, ready: true });
  },

  logout: () => {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(USER_KEY);
    set({ token: null, user: null });
    if (typeof window !== "undefined") window.location.href = "/login";
  },
}));
