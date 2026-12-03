#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""权限点一致性治理脚本 —— 后端 require_permission(...) vs 前端可分配清单。

后端在端点上声明 `require_permission("x")`，前端在
`frontend/src/config/permissions.ts` 维护"可分配给角色的清单"。两处人工双写、
无校验，漂移的症状是：
  - 后端有、前端无 → 角色页勾不到，功能对非超管等于关闭（够不着）
  - 前端有、后端无 → 勾了不生效（死点），且没人发现
本脚本对比两侧集合，有差异即 exit 1，可直接作 CI 门禁。

后端用 AST（不用正则）：`aliases=` 与多行调用用正则容易漏吃或误吃。
前端 permissions.ts 是纯字面量数组，按 module: / key: / label: 提取。

用法:
    python scripts/check_permissions.py            # 有差异 → exit 1
    python scripts/check_permissions.py --matrix   # 额外打印权限矩阵
    python scripts/check_permissions.py --root /opt/Prism
"""
from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path

BACKEND_SCAN_REL = ("backend", "app")
FRONTEND_PERMS_REL = ("frontend", "src", "config", "permissions.ts")

_MODULE_RE = re.compile(r'module:\s*"([^"]*)"')
_KEY_RE = re.compile(r'key:\s*"([^"]*)"')
_LABEL_RE = re.compile(r'label:\s*"([^"]*)"')


def collect_backend_perm_points(backend_app: Path):
    """AST 扫描 require_permission(...)。

    返回 (primary, aliases)，均为 dict[str, set[str]]，值是出现该权限点的文件集合。
    primary = 端点要求的点；aliases = 关键字 aliases=(...) 里的兼容别名。
    """
    if not backend_app.is_dir():
        raise SystemExit(f"[错误] 后端目录不存在：{backend_app}")
    primary: dict[str, set[str]] = {}
    aliases: dict[str, set[str]] = {}
    parsed = 0
    for path in sorted(backend_app.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as exc:
            print(f"[warn] 解析失败已跳过：{path}（{exc}）", file=sys.stderr)
            continue
        parsed += 1
        rel = path.as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            fname = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", None)
            if fname != "require_permission":
                continue
            for arg in node.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    primary.setdefault(arg.value, set()).add(rel)
            for kw in node.keywords:
                v = kw.value
                if kw.arg == "perm" and isinstance(v, ast.Constant) and isinstance(v.value, str):
                    primary.setdefault(v.value, set()).add(rel)
                elif kw.arg == "aliases":
                    items = v.elts if isinstance(v, (ast.Tuple, ast.List)) else [v]
                    for it in items:
                        if isinstance(it, ast.Constant) and isinstance(it.value, str):
                            aliases.setdefault(it.value, set()).add(rel)
    if parsed == 0:
        raise SystemExit(f"[错误] 在 {backend_app} 下没有解析到任何 .py")
    return primary, aliases


def collect_frontend_perm_points(perms_ts: Path):
    """解析 permissions.ts，返回 {perm: (module, label)}，保留文件中出现顺序。"""
    if not perms_ts.is_file():
        raise SystemExit(f"[错误] 前端权限清单不存在：{perms_ts}")
    result: dict[str, tuple[str, str]] = {}
    module = "未分组"
    for line in perms_ts.read_text(encoding="utf-8").splitlines():
        m = _MODULE_RE.search(line)
        if m:
            module = m.group(1)
        k = _KEY_RE.search(line)
        if k:
            lab = _LABEL_RE.search(line)
            result[k.group(1)] = (module, lab.group(1) if lab else "")
    if not result:
        raise SystemExit(f"[错误] 从 {perms_ts} 没解析出任何权限点（清单格式变了？）")
    return result


def main() -> int:
    root_default = Path(__file__).resolve().parents[1]
    ap = argparse.ArgumentParser(description="校验前后端权限点一致性")
    ap.add_argument("--root", default=str(root_default), help="仓库根（默认脚本上级目录）")
    ap.add_argument("--matrix", action="store_true", help="额外打印完整权限矩阵")
    args = ap.parse_args()

    root = Path(args.root).resolve()
    primary, aliases = collect_backend_perm_points(root.joinpath(*BACKEND_SCAN_REL))
    frontend = collect_frontend_perm_points(root.joinpath(*FRONTEND_PERMS_REL))

    missing_front = sorted(set(primary) - set(frontend))
    dead_front = sorted(set(frontend) - (set(primary) | set(aliases)))
    alias_kept = sorted(set(aliases) & set(frontend))

    print(f"[后端] 主权限点 {len(primary)} 个 / 兼容别名 {len(aliases)} 个")
    print(f"[前端] 可分配权限点 {len(frontend)} 个")

    if missing_front:
        print("\n✗ 后端有、前端无（角色页勾不到，功能对非超管等于关闭）：")
        for p in missing_front:
            print(f"    - {p}    ← {', '.join(sorted(primary[p]))}")
    if dead_front:
        print("\n✗ 前端有、后端无（死点：勾了不生效）：")
        for p in dead_front:
            mod, lab = frontend[p]
            print(f"    - {p}（{mod} / {lab}）")
    if alias_kept:
        print("\n∅ 兼容别名（后端双认，迁移期前端应保留）：")
        for p in alias_kept:
            print(f"    - {p}")

    if args.matrix:
        print("\n=== 权限矩阵（模块 / 权限点 / 状态 / 端点引用数）===")
        for p, (mod, lab) in frontend.items():
            mark = "主点" if p in primary else ("别名" if p in aliases else "!! 无后端")
            n = len(primary.get(p, set()) | aliases.get(p, set()))
            print(f"  {mod}  {p}  {mark}  {n}")

    print("\n" + "=" * 56)
    if not missing_front and not dead_front:
        print(f"一致性校验通过：后端 {len(primary)} 个点均可在前端分配")
        return 0
    print(f"一致性校验失败：前端缺 {len(missing_front)} 个点，另有 {len(dead_front)} 个死点")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
