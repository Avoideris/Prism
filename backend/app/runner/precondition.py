"""前置条件执行器：进程隔离 + 受限内置。

设计要点：
- Python 前置脚本在**独立子进程**中执行（不污染主进程、不共享内存），
  通过 stdin/stdout 传 JSON 交换变量，子进程受限 `__builtins__` 屏蔽危险内置。
- JS 前置脚本走 QuickJS Python 绑定（`quickjs` 包，见 requirements）。仍保留探测：
  绑定是二进制 wheel，换平台装不上时要诚实记 skipped，不许当成"脚本写错了"。
- 脚本要用的能力**只能白名单注入**（沙箱里没有 import、没有网络，连 uuid 都造不出来）：
  当前注入 ``uuid4()`` 与 ``captcha_ocr(url)``（§5.53），实现在 ``_PY_RUNNER`` 的模块层。
  加新能力往那里加，不要为了方便把 ``__import__`` 放回白名单。

对应审计严重偏离「前置沙箱 ZERO」：原主进程 `exec(pre)` 无隔离、未屏蔽危险内置。

边界说清（别把它当恶意代码隔离）：函数对象的 ``__globals__`` 是可达的，
``set_var.__globals__["__builtins__"]`` 这条路静态上在本文件存在之初就通（本轮无 shell，
未真机验证）。所以这个沙箱的定位是“防误伤 + 不污染主进程 + 超时可控”，不是防恶意脚本；
新增 ``captcha_ocr`` 没有改变这个威胁模型，但它确实把“出网”从不可能变成了可能，
所以那两道闸与“只回识别结果”的出口形式不要拆。真隔离是 Skills 运行时那条 P0
（``services/skill_runtime.py``），两件事不要混在一起讲。

数据通道一律走**二进制 + 显式 UTF-8**，不碰子进程的 `sys.stdin` / `sys.stdout`：
中文 Windows 上管道 stdin 的编码是 `gbk` + `surrogateescape`，父进程写的 UTF-8
字节会被解成一串孤立代理项，脚本里只要有一个汉字（注释也算）就死在
`compile()` 的 `UnicodeEncodeError: surrogates not allowed` 上，而传进去的中文
变量值则**静默**变成一串问号。两个症状都跟脚本本身毫无关系。
子进程侧的 `sys.stdout` 另有一层用途，见 `_PY_RUNNER` 里的 print 捕获。
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
import time
from typing import Any

from app.core.child_env import build_child_env

# 脚本 print / console 输出的回传上限。两种语言共用一个数：调试面板显示的是同一个
# 字段，两边各写一个 4000 就会在某次改动后悄悄变成两个数。
_OUTPUT_CAP = 4000

# 子进程侧：受限解释器（白名单内置 + set_var/variables 交换）。
# 用字符串把代码寄生子进程，避免依赖额外文件。
# `__OUTPUT_CAP__` 是占位符（见文件末尾的 replace）——这段源码里有 f-string 的花括号，
# 不能用 str.format。
_PY_RUNNER = '''
import io, json, sys, builtins

data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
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

# set_var 调过哪些键要单独记一笔：调用方（脚本模板调试端点）光靠"前后变量表做差"
# 分不清「赋了个与原值相同的值」和「压根没赋」——前者会显示成"什么都没发生"，
# 而脚本作者看着自己写的 set_var 只会怀疑沙箱坏了。执行期忽略这个键，纯诊断用。
_set_keys = []

def set_var(key, value):
    variables[key] = value
    if key not in _set_keys:
        _set_keys.append(key)

# ---- 注入能力：uuid 与验证码识别（§5.53）-------------------------------------
# 沙箱**故意**不给 __import__，所以脚本要用的能力只能由这里以白名单函数注入。
# 这几个函数定义在子进程**模块层**（受限之外），它们自己 import 得动；
# 用户脚本只拿到函数对象，仍然写不出 import。
#
# 只暴露 captcha_ocr（回**识别后的字符串**），不暴露“取字节”那一层：
# 后者等于给脚本一个通用内网读取器（拿它当 SSRF 探针），而“四个字符的识别结果”
# 这个出口的信息量小得多。两道闸：协议白名单 + 可选主机白名单（环境变量
# PRE_SCRIPT_HTTP_ALLOWLIST，逗号分隔 host 或 host:port；留空 = 不限制，开发默认）。
_HTTP_TIMEOUT_CAP = 15.0
_HTTP_BODY_CAP = 5 * 1024 * 1024
_OCR_ENGINE = []


def _prism_uuid4():
    """给脚本一个随机 uuid：白名单里没有 uuid/random/time，脚本自己造不出来。"""
    import uuid
    return str(uuid.uuid4())


def _prism_check_url(url):
    """出网前的两道闸。先查完再 import，所以没装 ddddocr 的机器上这两条也拦得住。"""
    import os
    from urllib.parse import urlsplit

    parts = urlsplit(str(url))
    if parts.scheme not in ("http", "https"):
        # file:// 与 data:// 能把本地文件塞进 OCR，等于用识别结果读文件。
        raise ValueError("captcha_ocr 只支持 http/https，收到的是 " + (parts.scheme or "(空)"))
    raw = os.environ.get("PRE_SCRIPT_HTTP_ALLOWLIST", "")
    allow = [x.strip() for x in raw.split(",") if x.strip()]
    if allow and parts.hostname not in allow and parts.netloc not in allow:
        raise ValueError(
            "captcha_ocr 目标不在白名单内："
            + parts.netloc
            + "（当前 PRE_SCRIPT_HTTP_ALLOWLIST="
            + ",".join(allow)
            + "）"
        )
    return str(url)


def _prism_captcha_ocr(url, timeout=10):
    """GET 一张验证码图 → ddddocr 识别 → 回字符串。

    失败一律抛异常（前置失败的语义由调用方定：接口级只让该步 error，
    用例级整例 error）。错误话术里**不带响应正文**：带了就等于把这个函数
    变成内网响应回显口。
    """
    target = _prism_check_url(url)
    import httpx

    try:
        limit = min(float(timeout), _HTTP_TIMEOUT_CAP)
    except Exception:
        limit = 10.0
    # 不跟跳转：验证码接口正常直接回图，一旦 302 就说明地址写错了（或被引到别处）
    with httpx.Client(timeout=limit, follow_redirects=False) as client:
        resp = client.get(target)
    if resp.status_code != 200:
        raise RuntimeError("取验证码图失败：HTTP " + str(resp.status_code))
    body = resp.content
    if len(body) > _HTTP_BODY_CAP:
        raise RuntimeError(
            "验证码响应 " + str(len(body)) + " 字节，超过 " + str(_HTTP_BODY_CAP) + " 上限"
        )
    if not body:
        raise RuntimeError("验证码响应是空的（0 字节），不是图片")
    try:
        import ddddocr
    except Exception as e:
        # 探测式，同 quickjs：没装就说没装，不诈称“识别不出来”
        raise RuntimeError(
            "未安装 ddddocr，验证码识别不可用："
            + str(e)
            + "；装法见 backend/requirements.txt（本机直连 pypi 会 SSL EOF，必须带镜像）"
        )
    if not _OCR_ENGINE:
        # DdddOcr() 要载 onnx 模型（约 1~2s）。子进程内复用，一段脚本识别多次只付一次。
        # show_ad=False 必须给：那条广告是 print 到 stdout 的，而 stdout 在本进程里
        # 同时是 JSON 回传通道（exec 期间虽已被 _captured 接走，但不值得赌这一手）。
        _OCR_ENGINE.append(ddddocr.DdddOcr(show_ad=False))
    return _OCR_ENGINE[0].classification(body)

_locals = {
    "set_var": set_var,
    "variables": variables,
    "uuid4": _prism_uuid4,
    "captcha_ocr": _prism_captcha_ocr,
}

restricted_globals = {"__builtins__": _builtins, "__name__": "__sandbox__"}

# print 在白名单里（脚本调试全靠它），但它写的是 sys.stdout —— 而 stdout 同时是
# 本进程回传 JSON 的通道。不接走的话，一个 print 就把 JSON 前面拼上一段脏数据，
# 父进程只会报"子进程输出解析失败"，跟 print 毫无关系。
_captured = io.StringIO()
_real_stdout = sys.stdout
sys.stdout = _captured
try:
    exec(compile(pre_script, "<precondition>", "exec"), restricted_globals, _locals)
    out = {"ok": True, "variables": variables}
except Exception as e:
    out = {"ok": False, "error": f"{type(e).__name__}: {e}", "variables": variables}
finally:
    sys.stdout = _real_stdout
out["output"] = _captured.getvalue()[:__OUTPUT_CAP__]
# 报错分支也要带 set_keys：脚本可能先 set 了两个变量、第三句才炸，
# 调试面板得能显示"炸之前已经赋了这些"。
out["set_keys"] = _set_keys
# 回传也走二进制：子进程的 sys.stdout 在中文 Windows 上是 gbk，非 ASCII 会再坏一次。
sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False, default=str).encode("utf-8"))
'''.replace("__OUTPUT_CAP__", str(_OUTPUT_CAP))


def run_pre_python(script: str, variables: dict[str, Any], timeout: float = 30.0) -> dict:
    """在独立子进程中执行 Python 前置脚本，返回更新后的变量集合。

    子进程隔离 + 受限内置，屏蔽危险操作（文件 IO、import、exec 等）。
    失败/超时不会影响主进程；返回 {"ok", "error?", "output?", "set_keys?", "variables"}。
    ``output`` 是脚本里 print 出来的内容（已与 JSON 通道隔开）；
    ``set_keys`` 是脚本调 ``set_var`` 落过的键名（执行期不用，给调试面板做"到底赋了没"）。
    """
    payload = json.dumps({"script": script, "variables": variables}, ensure_ascii=False, default=str)
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _PY_RUNNER],
            input=payload.encode("utf-8"),
            capture_output=True,
            timeout=timeout,
            # 不传 env 就是隐式继承父进程全量环境，SECRET_KEY / DATABASE_URL 一并
            # 递给用户写的脚本。沙箱挡不住这件事（见本文件开头对 __globals__ 的说明），
            # 所以从环境侧断掉。
            env=build_child_env(),
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "前置脚本执行超时", "variables": variables}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"子进程启动失败: {e}", "variables": variables}

    # stderr 是**诊断**通道（解释器自己的 traceback），它仍按子进程 locale 编码写出，
    # 所以只能容错解码——为了看一眼报错而抛 UnicodeDecodeError 是最坏的结果。
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip()[:500]
        return {"ok": False, "error": f"子进程异常: {detail}", "variables": variables}
    try:
        return json.loads(proc.stdout.decode("utf-8"))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"子进程输出解析失败: {e}", "variables": variables}


def _quickjs_available() -> bool:
    try:
        import quickjs  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


# 沙箱侧前奏：print / console 捕获 + set_var 记键，与 `_PY_RUNNER` 里那两件事一一对应。
#
# 裸的 `quickjs.Context()` 里**没有** console（也没有 print / require / std / os）：
# 不给就位的话，`console.log("x")` 会炸在 `ReferenceError: 'console' is not defined` 上——
# 装上 quickjs 反而把原来"整段跳过"变成"整段报错"，脚本作者只会以为自己写错了。
#
# 单独一次 eval，**不**与用户脚本拼接：拼了的话 QuickJS 报的行号会整体偏移，
# 作者拿着 "line 7" 去数自己写的第 7 行，数到的是别的语句。
_JS_PRELUDE = """
var __PRISM_OUT = [];
var __PRISM_SET = [];
function __prismFmt(v) {
  if (typeof v === "string") return v;
  try {
    var s = JSON.stringify(v);
    return s === undefined ? String(v) : s;
  } catch (e) {
    return String(v);
  }
}
function print() {
  var parts = [];
  for (var i = 0; i < arguments.length; i++) parts.push(__prismFmt(arguments[i]));
  __PRISM_OUT.push(parts.join(" "));
}
var console = { log: print, info: print, warn: print, error: print, debug: print };
function set_var(k, v) {
  VARIABLES[k] = v;
  if (__PRISM_SET.indexOf(String(k)) < 0) __PRISM_SET.push(String(k));
}
function get_variables() { return VARIABLES; }
"""

# 与 `_PY_RUNNER` 用同一个 `_OUTPUT_CAP`（定义在本文件开头）。


def run_pre_js(script: str, variables: dict[str, Any], timeout: float = 30.0) -> dict:
    """在 QuickJS 沙箱中执行 JS 前置脚本，返回更新后的变量集合。

    返回结构与 :func:`run_pre_python` 对齐：``{"ok", "error?", "output", "set_keys", "variables"}``
    （调试面板与执行引擎两边都按同一组键读，JS 少一个键就少显示一块）。
    沙箱里暴露 ``set_var(name, value)`` / ``get_variables()`` / ``print`` / ``console.*``。

    仍保留探测：quickjs 是二进制 wheel，装不上的机器返回 ``skipped``（不诈称执行）。
    """
    if not _quickjs_available():
        return {
            "ok": False,
            "skipped": True,
            "error": "未安装 quickjs（pip install quickjs），JS 前置脚本暂不可执行",
            "variables": variables,
        }
    import quickjs

    ctx = quickjs.Context()
    try:
        # 先把变量注入为 JS 全局对象（仅读快照，修改走 set_var）
        ctx.eval(f"var VARIABLES = {json.dumps(variables, ensure_ascii=False, default=str)};")
        ctx.eval(_JS_PRELUDE)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"沙箱初始化失败: {type(e).__name__}: {e}", "variables": variables}

    # set_time_limit 的单位是**秒**（`Sets the CPU time limit in seconds`，内部用 C 的
    # clock()）。原来写的 `int(timeout * 1000)` 等于批了 30000 秒 ≈ 8.3 小时：一句
    # while(true) 就把这个 worker 钉到天亮，而"30 秒超时"这句承诺从来没生效过。
    # 沙箱里没有 IO，CPU 时间与墙上时间基本重合，所以这个数就是用户看到的秒数。
    limit = max(1, math.ceil(timeout))
    ctx.set_time_limit(limit)
    error: str | None = None
    started = time.monotonic()
    try:
        ctx.eval(script)
    except Exception as e:  # noqa: BLE001
        # 中断异常的原话是 `InternalError: interrupted`，一个字都指不到"超时"。
        # 但也不能光看这串文字就改判——脚本自己 throw 一句带 interrupted 的话也长这样，
        # 所以再要求耗时确实到了限额（墙上时间 ≥ CPU 时间，这是必要条件）。
        if "interrupted" in str(e) and (time.monotonic() - started) >= limit * 0.9:
            error = f"JS 前置脚本执行超时（超过 {limit} 秒）"
        else:
            error = f"{type(e).__name__}: {e}"

    # 读回来之前必须撤掉限额：中断是按"自 set_time_limit 起累计的 CPU 时间"判的，
    # 不撤的话下面这几句 eval 会立刻再中断一次，output / set_keys / 变量全部取不到。
    ctx.set_time_limit(-1)

    out: dict[str, Any] = {"ok": error is None, "variables": variables}
    if error:
        out["error"] = error
    try:
        out["output"] = (ctx.eval("__PRISM_OUT.join('\\n')") or "")[:_OUTPUT_CAP]
    except Exception:  # noqa: BLE001
        out["output"] = ""  # 脚本把 __PRISM_OUT 覆盖了，取不到就算了，别连带判失败
    try:
        out["set_keys"] = json.loads(ctx.eval("JSON.stringify(__PRISM_SET)"))
    except Exception:  # noqa: BLE001
        out["set_keys"] = []
    # 报错分支也要读回变量与 output：脚本可能先 set 了两个变量、第三句才炸，
    # 调试面板得能显示"炸之前已经赋了这些"（Python 侧同理，见 _PY_RUNNER 末尾）。
    try:
        updated = json.loads(ctx.eval("JSON.stringify(get_variables())"))
        out["variables"] = {str(k): v for k, v in updated.items()}
    except Exception as e:  # noqa: BLE001
        if error is None:
            out["ok"] = False
            out["error"] = f"变量回传失败: {type(e).__name__}: {e}"
    return out
