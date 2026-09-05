"""本机录制：会话令牌、客户端脚本、过期清扫。

**为什么要有「本机录制」这条路**：服务端录制（`browser_recorder`）要在服务器上开一个
**有头**浏览器，容器里为此得驮上 Xvfb + x11vnc + noVNC + 窗口管理器 + 中文字体，
用户还得隔着 VNC 网页去点——延迟、字体、输入法、剪贴板全是坑。而录制真正需要的
「服务端能力」只有一件：把 codegen 产出的那段 `--target=python-pytest` 文本翻成
步骤与元素（`codegen_parser`），**那一层根本不碰浏览器**。所以把浏览器搬回用户自己
的机器，服务端只收文本，录制体验与服务器依赖同时变好。

执行侧不动：跑用例仍然用服务器上的 Playwright（`runner/ui_runner.py`）。

**为什么 upload 端点是 token 鉴权、而不是登录态**：回传的调用方是用户机器上的
`Invoke-RestMethod` / `curl`，它没有浏览器会话。把用户的长期 JWT 写进一个会落在
`%TEMP%`、还会被贴到聊天里的 `.ps1` 才是真正危险的做法。所以这里沿用本仓已有的
`X-CI-Token`（`api/v1/ci.py` 的 Webhook 端点，同样无登录态）那套口径，并且把权限
收得更紧：只认一个会话 id、只能调这一个写端点、2 小时过期，而且只在会话还是
`pending` 时能写——脚本一旦收到，同一个 token 再也改不了任何东西。
会话行里记着 `user_id` / `project_id`，产出的用例归属仍然是可追溯的。
"""
from __future__ import annotations

import hashlib
import os
import secrets
import sys
import uuid
from datetime import timedelta
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.mixins import utcnow
from app.models.testdesign import RecordingSession

# 会话有效期。本机录制是"人在浏览器里慢慢点"，比服务端录制长得多；
# 但也不能无限长——token 明文就摆在用户屏幕上，2 小时足够一次录制。
SESSION_TTL = timedelta(hours=2)

# 回传脚本大小上限。codegen 产物是人手点出来的 pytest 文本，正常几 KB；
# 512KB 已经是"点了一万次"的量级，再大就不是录制脚本了。
MAX_SCRIPT_BYTES = 512 * 1024

# 拿不到已安装版本时的兜底 pin（与 requirements.txt 对齐）。
_FALLBACK_PLAYWRIGHT_PIN = "1.42.0"


def playwright_pin() -> str:
    """客户端该装哪个 playwright 版本 —— 以**服务端已装的版本**为准。

    不写死常量：`codegen_parser` 认的是服务端这个版本的 codegen 产物形态
    （`get_by_role` / `internal:*` 那套串）。客户端版本漂到别的大版本上，
    可能产出 parser 没覆盖的 API，排查时又看不出来是版本问题。
    """
    try:
        return version("playwright")
    except PackageNotFoundError:
        return _FALLBACK_PLAYWRIGHT_PIN


def server_recording_ready() -> tuple[bool, str]:
    """服务端能不能自己开一个**有头**浏览器录制。

    这是"录制位置"默认值的依据。两条路的体验差得很远：服务端能开窗口时，用户
    点一下就看到浏览器；开不了时（无图形环境的容器）只能给客户端脚本让用户去
    自己电脑上执行。默认值猜错，用户会以为功能坏了。

    判定两件事，都便宜（不起进程、不 import playwright 的 sync API）：
      1. 有没有图形环境 —— Windows/macOS 上跑后端就等于坐在桌面前，恒真；
         Linux 只看 DISPLAY / WAYLAND_DISPLAY，这与 codegen 实际的失败条件
         （"Missing X server or $DISPLAY"）是同一个判据。
      2. 有没有下过浏览器内核 —— `playwright install` 的落点里有没有 chromium-*。
         少了它 codegen 起来也会立刻退，报错里只有一句英文 node 栈。

    Returns: (能不能, 给人看的原因)。能的时候原因也给，前端要显示"浏览器会开在
    服务器上"这类说明。
    """
    if sys.platform.startswith("linux"):
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return False, "服务器没有图形环境（DISPLAY 未设置），无法在服务器上打开浏览器窗口"
        display = "虚拟屏幕" if os.environ.get("DISPLAY") else "Wayland"
        where = f"服务器上有{display}"
    elif sys.platform == "darwin":
        where = "后端跑在 macOS 桌面上"
    elif sys.platform.startswith("win"):
        where = "后端跑在 Windows 桌面上"
    else:
        return False, f"未知平台 {sys.platform}，无法判断能否打开浏览器窗口"

    if not _has_browser_kernel():
        return False, "服务器上没有下载过 Playwright 浏览器内核（需要执行 playwright install chromium）"
    return True, where


def _has_browser_kernel() -> bool:
    """`playwright install` 的落点里有没有 chromium 内核目录。

    路径口径抄 playwright 自己的默认值：环境变量优先，其次各平台的用户缓存目录。
    只看目录名前缀，不校验可执行文件——版本号（chromium-1105 之类）跟 playwright
    版本绑定，写死会随升级失效。
    """
    override = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if override == "0":
        return True  # 0 = 内核装进 pip 包里，装了 playwright 就有
    if override:
        roots = [Path(override)]
    elif sys.platform.startswith("win"):
        roots = [Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"]
    elif sys.platform == "darwin":
        roots = [Path.home() / "Library" / "Caches" / "ms-playwright"]
    else:
        roots = [Path.home() / ".cache" / "ms-playwright"]
    for root in roots:
        try:
            if any(p.is_dir() and p.name.startswith("chromium-") for p in root.iterdir()):
                return True
        except OSError:
            continue
    return False



def new_session_id() -> str:
    """与 `browser_recorder.Recording.id` 同形（uuid hex），两种来源共用一套路径参数。"""
    return uuid.uuid4().hex


def issue_token() -> str:
    return secrets.token_urlsafe(24)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def token_matches(token: str, token_hash: str | None) -> bool:
    """定长比较，别用 ``==``：token 是攻击者可反复试的输入。"""
    if not token or not token_hash:
        return False
    return secrets.compare_digest(hash_token(token), token_hash)


async def sweep_expired_sessions(db: AsyncSession) -> None:
    """把过了期还在等回传的会话标成 expired。

    刻意做成"建新会话时顺手清"的懒清扫（同 `browser_recorder._sweep_dead_sessions`
    的思路），不引入后台任务：录制会话是低频过程数据，多一个常驻循环不值得。
    """
    await db.execute(
        update(RecordingSession)
        .where(RecordingSession.status == "pending", RecordingSession.expires_at < utcnow())
        .values(status="expired")
    )


async def get_session(db: AsyncSession, recording_id: str) -> RecordingSession | None:
    return await db.scalar(select(RecordingSession).where(RecordingSession.id == recording_id))


def session_info(session: RecordingSession) -> dict:
    """回给前端轮询的状态。字段与 `browser_recorder.recording_info` 对齐，前端一套渲染。"""
    script = session.script or ""
    return {
        "id": session.id,
        "origin": session.origin,
        "status": "recording" if session.status == "pending" else "stopped",
        "session_status": session.status,
        "started_at": session.created_at.timestamp() if session.created_at else None,
        "duration_seconds": (
            max(0, round((utcnow() - session.created_at).total_seconds()))
            if session.created_at
            else 0
        ),
        "script_ready": bool(script.strip()),
        "exit_code": None,
        "error": session.error or "",
        "client_version": session.client_version or "",
    }


def upload_url(base_url: str, api_prefix: str, recording_id: str) -> str:
    return f"{base_url.rstrip('/')}{api_prefix}/design/recordings/{recording_id}/upload"


def _ps_quote(value: str) -> str:
    """PowerShell 单引号串转义。

    必须做：`url` 是用户在输入框里填的，带一个单引号就能把脚本的引号闭合掉
    （在用户自己机器上执行的脚本里注入命令）。PowerShell 单引号内不解析转义，
    唯一要处理的就是把 `'` 写成 `''`。
    """
    return value.replace("'", "''")


def _sh_quote(value: str) -> str:
    """POSIX shell 单引号串转义：闭合 → 插入转义的引号 → 再打开。"""
    return value.replace("'", "'\\''")



def render_powershell(url: str, target: str, token: str, pin: str) -> str:
    """Windows 客户端脚本。

    三个刻意的选择：
      - 优先 `--channel=msedge`：Win10/11 自带 Edge，省掉约 150MB 的 Chromium 下载；
        失败再退 chrome，最后才 `playwright install chromium`。
      - 回传用 `ReadAllBytes` 而不是 `-Body <string>`：PowerShell 5.1 的字符串编码
        跟着 ContentType 猜，中文脚本容易回传成乱码；字节流是原样。
      - 浏览器关掉 codegen 就退出，脚本随后自动回传——用户不需要回页面点"停止"。

    **落盘必须带 UTF-8 BOM**（前端下载时前缀 `\\ufeff`，见 BrowserRecorderModal）。
    Windows PowerShell 5.1 对**没有 BOM** 的文件按系统 ANSI 代码页解码，本脚本里的
    中文注释被按 GBK 拆开后，UTF-8 三字节序列的尾字节会漏成 ASCII 的引号/反引号，
    解析直接报「字符串缺少终止符」——已实测：无 BOM 版 `Parser::ParseFile` 报错，
    带 BOM 版通过。粘贴进窗口这条路没有这个问题（剪贴板是 UTF-16 文本）。
    """
    q_url, q_target, q_token = _ps_quote(url), _ps_quote(target), _ps_quote(token)
    return f"""# Prism 本机录制客户端（会话 {target.rsplit('/', 2)[-2]}）
# 用法：另存为 .ps1 双击，或整段粘进 PowerShell 窗口。
# 浏览器关闭后脚本会自动把录制结果回传给平台，然后回页面点「生成用例」。
$ErrorActionPreference = 'Stop'

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {{
    Write-Host '[x] 没找到 python。装一个 Python 3.10+（勾选 Add to PATH）后重跑本脚本。' -ForegroundColor Red
    exit 1
}}

$tmp = Join-Path $env:TEMP ('prism-recording-' + [guid]::NewGuid().ToString('N') + '.py')
Write-Host '[1/3] 准备 playwright {pin} …'
python -m pip install --quiet "playwright=={pin}"

Write-Host '[2/3] 打开浏览器开始录制。录完直接关掉浏览器窗口。'
$codegen = @('-m', 'playwright', 'codegen', '--target=python-pytest', "--output=$tmp")
# 依次尝试：系统 Edge → 系统 Chrome → Playwright 自带内核（要下载约 150MB）。
# 变量不叫 $args：那是 PowerShell 的自动变量，脚本作用域里赋值会拿到警告或诡异行为。
$ok = $false
foreach ($ch in @('msedge', 'chrome', '')) {{
    if (-not $ch) {{
        Write-Host '    本机没有 Edge/Chrome，改用 Playwright 自带内核（首次要下载）…'
        python -m playwright install chromium
    }}
    $pwArgs = $codegen + $(if ($ch) {{ @("--channel=$ch") }} else {{ @() }}) + @('{q_url}')
    & python @pwArgs
    if ($LASTEXITCODE -eq 0) {{ $ok = $true; break }}
    Write-Host ("    用 " + $(if ($ch) {{ $ch }} else {{ '自带内核' }}) + " 启动失败，换下一个…") -ForegroundColor Yellow
}}
if (-not $ok) {{ Write-Host '[x] 浏览器起不来，看上面的报错。' -ForegroundColor Red; exit 1 }}
if (-not (Test-Path $tmp)) {{ Write-Host '[x] 没有生成脚本：录制过程中至少要操作一次。' -ForegroundColor Red; exit 1 }}

Write-Host '[3/3] 回传录制结果 …'
Invoke-RestMethod -Method Post -Uri '{q_target}?client_version={pin}' `
    -Headers @{{ 'X-Record-Token' = '{q_token}' }} `
    -ContentType 'text/plain; charset=utf-8' `
    -Body ([System.IO.File]::ReadAllBytes($tmp)) | Out-Null
Remove-Item $tmp -ErrorAction SilentlyContinue
Write-Host '[ok] 已回传。回到平台页面点「生成用例」。' -ForegroundColor Green
"""


def render_shell(url: str, target: str, token: str, pin: str) -> str:
    """macOS / Linux 客户端脚本。

    这里不试 `--channel`：Linux 上装了 Chrome 的机器是少数，直接用 Playwright
    自带内核最稳（`playwright install chromium` 幂等，装过就秒过）。
    必须有图形界面：codegen 是有头浏览器，纯 SSH 会话跑不起来。
    """
    q_url, q_target, q_token = _sh_quote(url), _sh_quote(target), _sh_quote(token)
    return f"""#!/usr/bin/env bash
# Prism 本机录制客户端（会话 {target.rsplit('/', 2)[-2]}）
# 用法：bash prism-record.sh —— 需要本机有图形界面（codegen 是有头浏览器）。
set -euo pipefail

PY="$(command -v python3 || command -v python || true)"
if [ -z "$PY" ]; then
  echo "[x] 没找到 python3，先装一个 Python 3.10+ 再重跑。" >&2
  exit 1
fi

tmp="$(mktemp -t prism-recording.XXXXXX.py)"
echo "[1/3] 准备 playwright {pin} …"
"$PY" -m pip install --quiet "playwright=={pin}"
"$PY" -m playwright install chromium

echo "[2/3] 打开浏览器开始录制。录完直接关掉浏览器窗口。"
"$PY" -m playwright codegen --target=python-pytest --output="$tmp" '{q_url}'

if [ ! -s "$tmp" ]; then
  echo "[x] 没有生成脚本：录制过程中至少要操作一次。" >&2
  exit 1
fi

echo "[3/3] 回传录制结果 …"
curl -sS -f -X POST '{q_target}?client_version={pin}' \\
  -H 'X-Record-Token: {q_token}' \\
  -H 'Content-Type: text/plain; charset=utf-8' \\
  --data-binary "@$tmp" >/dev/null
rm -f "$tmp"
echo "[ok] 已回传。回到平台页面点「生成用例」。"
"""
