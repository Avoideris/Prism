"""前置条件执行器：进程隔离 + 受限内置。

设计要点：
- Python 前置脚本在**独立子进程**中执行（不污染主进程、不共享内存），
  通过 stdin/stdout 传 JSON 交换变量，子进程受限 `__builtins__` 屏蔽危险内置。
- JS 前置脚本探测 QuickJS Python 绑定（`quickjs` 包）；未安装则诚实记录 skipped，

对应审计严重偏离「前置沙箱 ZERO」：原主进程 `exec(pre)` 无隔离、未屏蔽危险内置。
"""
from __future__ import annotations

import json
import subprocess
import sys
from typing import Any

# 子进程侧：受限解释器（白名单内置 + set_var/variables 交换）。
# 用字符串把代码寄生子进程，避免依赖额外文件。
_PY_RUNNER = '''
import json, sys, builtins

data = json.loads(sys.stdin.read())
variables = data.get("variables", {})
pre_script = data.get("script", "")

# 受限内置白名单：屏蔽 open/exec/eval/__import__/compile/globals/locals 等危险项。
# 用 builtins 模块显式取属性，避免 __builtins__ 在子进程为 module/dict 的歧义。
_safe_names = [
    "abs","all","any","bool","dict","enumerate","float","format","hash","hex",
    "int","len","list","map","max","min","oct","print","range","round","set",
    "sorted","str","sum","tuple","zip","isinstance","type",
    "Exception","ValueError","TypeError","KeyError","RuntimeError",
]
_builtins = {}
for _n in _safe_names:
    if hasattr(builtins, _n):
        _builtins[_n] = getattr(builtins, _n)
# 受控白名单常量
_builtins.update({"None": None, "True": True, "False": False})

def set_var(key, value):
    variables[key] = value

_locals = {"set_var": set_var, "variables": variables}

restricted_globals = {"__builtins__": _builtins, "__name__": "__sandbox__"}
try:
    exec(compile(pre_script, "<precondition>", "exec"), restricted_globals, _locals)
    out = {"ok": True, "variables": variables}
except Exception as e:
    out = {"ok": False, "error": f"{type(e).__name__}: {e}", "variables": variables}
sys.stdout.write(json.dumps(out, ensure_ascii=False, default=str))
'''


def run_pre_python(script: str, variables: dict[str, Any], timeout: float = 30.0) -> dict:
    """在独立子进程中执行 Python 前置脚本，返回更新后的变量集合。

    子进程隔离 + 受限内置，屏蔽危险操作（文件 IO、import、exec 等）。
    失败/超时不会影响主进程；返回 {"ok", "error?", "variables"}。
    """
    payload = json.dumps({"script": script, "variables": variables}, ensure_ascii=False, default=str)
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _PY_RUNNER],
            input=payload,
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "前置脚本执行超时", "variables": variables}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"子进程启动失败: {e}", "variables": variables}

    if proc.returncode != 0:
        return {"ok": False, "error": f"子进程异常: {proc.stderr.strip()[:500]}", "variables": variables}
    try:
        return json.loads(proc.stdout)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"子进程输出解析失败: {e}", "variables": variables}


def _quickjs_available() -> bool:
    try:
        import quickjs  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def run_pre_js(script: str, variables: dict[str, Any], timeout: float = 30.0) -> dict:
    """在 QuickJS 沙箱中执行 JS 前置脚本，返回更新后的变量集合。

    探测式：未安装 quickjs 时返回 skipped 状态（不诈称执行）。
    JS 沙箱里暴露 set_var(name, value) / get_variables()，回传变量增量。
    """
    if not _quickjs_available():
        return {"ok": False, "skipped": True, "error": "未安装 quickjs（pip install quickjs），JS 前置脚本暂不可执行", "variables": variables}
    try:
        import quickjs

        ctx = quickjs.Context()
        # 先把变量注入为 JS 全局对象（仅读快照，修改走 set_var）
        ctx.eval(f"var VARIABLES = {json.dumps(variables, ensure_ascii=False, default=str)};")
        ctx.eval("function set_var(k, v){ VARIABLES[k] = v; }")
        ctx.eval("function get_variables(){ return VARIABLES; }")
        ctx.set_time_limit(int(timeout * 1000))
        ctx.eval(script)
        updated = json.loads(ctx.eval("JSON.stringify(get_variables())"))
        return {"ok": True, "variables": {str(k): v for k, v in updated.items()}}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}", "variables": variables}
