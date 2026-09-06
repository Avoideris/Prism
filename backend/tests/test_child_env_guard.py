"""守卫：新加的子进程启动点不许绕过 build_child_env。

单点修复挡不住这类问题复发——泄漏面是"每一个 subprocess 调用"，而不是某一行代码。
本项目已经有过一次：六个启动点里五个写了 `os.environ.copy()`，第六个
（precondition.py）干脆连 `env=` 都没传，隐式继承了全量环境，而它恰好是跑用户
脚本的那个。人工 review 六处漏一处是常态，所以把规则钉进测试。

规则：`backend/app` 下每个 `subprocess.run` / `subprocess.Popen` 必须满足其一

1. `env=build_child_env(...)`，或 `env=<某变量>` 且该变量在同一函数里由
   `build_child_env(...)` 赋值；
2. argv[0] 在 TRUSTED_ARGV0 白名单里——跑的是可信二进制、命令行由我们自己拼。

照 test_sse_headers.py 的写法：用 AST 而不是正则，因为要区分
`env=build_child_env()` 和 `env=os.environ.copy()`，正则做不到。
"""
from __future__ import annotations

import ast
from pathlib import Path

_APP_DIR = Path(__file__).resolve().parents[1] / "app"
_BUILDER = "build_child_env"

# 这些 argv[0] 跑的是可信二进制，且命令行完全由我们拼；它们不执行用户代码，
# 反而常常依赖完整环境（git 要 SSH/证书配置，taskkill 要 SystemRoot）。
# 加进来之前先问一句：这个进程会不会执行用户提供的代码？会就不该在这里。
TRUSTED_ARGV0 = frozenset({"git", "taskkill", "kill", "allure", "allure.bat"})


def _argv0(node: ast.Call) -> str | None:
    """取第一个位置参数列表的首元素，形如 ["git", "clone", ...] -> "git"。"""
    if not node.args:
        return None
    first = node.args[0]
    if isinstance(first, (ast.List, ast.Tuple)) and first.elts:
        head = first.elts[0]
        if isinstance(head, ast.Constant) and isinstance(head.value, str):
            return head.value
    return None


def _is_builder_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    return name == _BUILDER


def _builder_locals(scope: ast.AST) -> set[str]:
    """同一函数体内由 build_child_env(...) 赋值出来的变量名。"""
    names: set[str] = set()
    for node in ast.walk(scope):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and _is_builder_call(node.value):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
    return names


def _subprocess_calls() -> list[tuple[str, ast.Call, set[str]]]:
    """(相对路径:行号, 调用节点, 所在函数里的 builder 变量名)。"""
    found: list[tuple[str, ast.Call, set[str]]] = []
    for path in sorted(_APP_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        # 先把每个函数体扫一遍，拿到 builder 变量名，再找里面的 subprocess 调用。
        scopes: list[ast.AST] = [tree]
        scopes += [
            n
            for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]
        seen: set[int] = set()
        for scope in scopes:
            builders = _builder_locals(scope)
            for node in ast.walk(scope):
                if not isinstance(node, ast.Call) or id(node) in seen:
                    continue
                func = node.func
                if not isinstance(func, ast.Attribute) or func.attr not in {"run", "Popen"}:
                    continue
                if getattr(func.value, "id", "") != "subprocess":
                    continue
                seen.add(id(node))
                rel = path.relative_to(_APP_DIR.parent).as_posix()
                found.append((f"{rel}:{node.lineno}", node, builders))
    return found


def test_scanner_still_finds_the_subprocess_sites():
    """下限只用来确认扫描器没失效；启动点增减时按实际数改。"""
    calls = _subprocess_calls()
    assert len(calls) >= 8, f"只扫到 {len(calls)} 个子进程启动点，守卫大概已经失效"


def test_every_subprocess_uses_the_shared_builder():
    offenders: list[str] = []
    for where, node, builders in _subprocess_calls():
        argv0 = _argv0(node)
        if argv0 in TRUSTED_ARGV0:
            continue
        env_kw = next((kw.value for kw in node.keywords if kw.arg == "env"), None)
        if env_kw is None:
            offenders.append(f"{where} 没传 env=（隐式继承父进程全量环境）")
            continue
        if _is_builder_call(env_kw):
            continue
        if isinstance(env_kw, ast.Name) and env_kw.id in builders:
            continue
        offenders.append(f"{where} 的 env= 不是来自 {_BUILDER}()")
    assert offenders == [], (
        f"这些子进程会拿到未过滤的环境（SECRET_KEY 是 JWT 签名密钥兼 Fernet 派生源，"
        f"DATABASE_URL 自带库口令）：{offenders}\n"
        f"跑用户代码用 {_BUILDER}()；跑可信二进制用 {_BUILDER}(inherit_system=True) "
        f"或把 argv[0] 加进 TRUSTED_ARGV0，加之前先确认它不执行用户代码。"
    )


def test_no_raw_environment_copies_outside_the_builder():
    """`os.environ.copy()` / `dict(os.environ)` / `**os.environ` 只该出现在 child_env.py。"""
    patterns = ("os.environ.copy()", "dict(os.environ)", "**os.environ")
    offenders: list[str] = []
    for path in sorted(_APP_DIR.rglob("*.py")):
        if path.name == "child_env.py":
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            if any(p in code for p in patterns):
                offenders.append(f"{path.relative_to(_APP_DIR.parent).as_posix()}:{lineno}")
    assert offenders == [], (
        f"整体拷贝环境的写法只应在 core/child_env.py 里出现一次，这些地方绕过了它：{offenders}"
    )
