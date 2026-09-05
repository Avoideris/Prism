#!/bin/sh
# Prism 后端容器入口。
#
# 做五件事：备密钥 → 起虚拟屏幕 → 等库 → 迁库 → 起服务。
#   0. SECRET_KEY 没给就随机生成一次并持久化（见下方代码块），保证零参数 up -d 也起得来。
#   0.5 起 Xvfb + x11vnc + noVNC —— **默认跳过**（ENABLE_RECORDER_VNC 默认 false）。
#      只有「隔着网页操作服务器上的浏览器」这条录制路才需要；默认录制走用户自己的
#      电脑（见 app/services/local_recording.py），服务器不需要图形环境。
#      镜像没装（WITH_RECORDER_VNC=false，也是默认）时只打印提示，不影响后端启动。
#   1. alembic upgrade head 带重试：compose 的 healthcheck 已经等过 MySQL 一轮，
#      但 MySQL 首次初始化（建库、建用户）比 healthcheck 通过还晚一点，所以这里再兜一层。
#      alembic 读的 URL 由 alembic/env.py 从 DATABASE_URL 派生（+aiomysql → +pymysql），
#      alembic.ini 里那行硬编码 URL 是无效的，不用管。
#   2. 起 uvicorn，**故意不带 --workers**：
#      多进程会让 SSE 执行日志串流（没接 Redis 背板时读不到别的进程写的帧），
#      而且进程内的定时任务调度循环会每个进程各触发一遍同一个计划。
#      要横向扩容：先把 REDIS_URL 接上，再把 scheduler 拆成单独一个只跑调度的容器。
#   3. 允许完全接管：`docker compose run backend <任意命令>` 会走到最后的 exec "$@"。
set -e

# 0. SECRET_KEY 兜底，让 `docker compose up -d` 不用先写 .env 就能起：
#    没给就随机生成一次，落在 SECRET_KEY_FILE（默认 /app/backend/.secrets/secret_key，
#    compose 把它 bind mount 到宿主机 backend/.secrets/），之后每次启动复用同一个值。
#    为什么必须持久化：这个值同时派生 core/crypto 的 Fernet 密钥，一换，库里加密的
#    LLM API Key 和被测库密码就全部解不开，只能在界面上重填。
#    为什么放在 exec "$@" 之前：`docker compose run backend pytest` 这类接管命令
#    同样要过 app/config.py 的 SECRET_KEY 校验，否则一样起不来。
SECRET_KEY_FILE="${SECRET_KEY_FILE:-/app/backend/.secrets/secret_key}"
if [ -z "${SECRET_KEY:-}" ]; then
    if [ -s "$SECRET_KEY_FILE" ]; then
        SECRET_KEY=$(cat "$SECRET_KEY_FILE")
        echo "[secret] 复用 $SECRET_KEY_FILE 中的 SECRET_KEY"
    else
        mkdir -p "$(dirname "$SECRET_KEY_FILE")" 2>/dev/null || true
        SECRET_KEY=$(python -c 'import secrets; print(secrets.token_urlsafe(48))')
        if (umask 077; printf '%s\n' "$SECRET_KEY" > "$SECRET_KEY_FILE") 2>/dev/null; then
            echo "[secret] 未提供 SECRET_KEY，已随机生成并写入 $SECRET_KEY_FILE（别删、别提交）"
        else
            echo "[fatal] 写不进 $SECRET_KEY_FILE：密钥每次重启都会变，已入库的 API Key 与被测库密码将解不开。" >&2
            echo "[fatal] 修好该目录的写权限，或在根目录 .env 里显式给 SECRET_KEY。" >&2
            exit 1
        fi
    fi
    export SECRET_KEY
fi

# 0.5 【服务器录制】用的虚拟显示器 + VNC 通道。默认整段跳过。
#
#     什么时候才需要：只有走「在服务器上开浏览器、隔着 noVNC 网页去点」这条录制路时。
#     默认那条路是「我的电脑」——浏览器开在使用者自己的机器上，客户端脚本把 codegen
#     产出的 pytest 文本回传给平台（app/services/local_recording.py），服务器一侧
#     完全不需要 X server。UI 用例**执行**也不需要：那是 headless。
#
#     为什么这条路需要：录制走 `python -m playwright codegen`，它必须开一个**有头**浏览器
#     窗口给人点。容器里没有 X server 时 codegen 会立刻退出，表现就是
#     browser_recorder.py 注释里第 2 条写的「接口回『已打开』、进程其实 2 秒前就死了」。
#
#     为什么还要 VNC：Xvfb 只是把窗口画在服务器的虚拟屏幕上，你在自己电脑前看不见。
#     x11vnc 把这块屏幕导出成 VNC，websockify + noVNC 再把它变成一个网页，
#     于是你在浏览器里就能操作服务器上的录制窗口。
#
#     DISPLAY 必须在这里 export：browser_recorder.py 是 `dict(os.environ)` 整份拷给
#     子进程的（那里有注释说明为什么不能只传一个变量），所以后端进程有 DISPLAY，
#     codegen 才有 DISPLAY。
start_recorder_display() {
    if [ -n "${DISPLAY:-}" ]; then
        echo "[vnc] 已存在 DISPLAY=$DISPLAY，用现成的，不启动内置 Xvfb"
        return 0
    fi
    if ! command -v Xvfb >/dev/null 2>&1; then
        echo "[vnc] 镜像里没有 Xvfb（构建时 WITH_RECORDER_VNC=false），跳过。" >&2
        echo "[vnc] 后果：UI 用例执行不受影响（默认 headless），但浏览器录制会起不来。" >&2
        return 0
    fi

    _dnum="${RECORDER_DISPLAY_NUM:-99}"
    _screen="${RECORDER_SCREEN:-1920x1080x24}"
    # 容器非正常退出会留下 X 锁文件，不清掉下次 Xvfb 直接报 "Server is already active"
    rm -f "/tmp/.X${_dnum}-lock" "/tmp/.X11-unix/X${_dnum}" 2>/dev/null || true
    Xvfb ":${_dnum}" -screen 0 "$_screen" -nolisten tcp >/tmp/xvfb.log 2>&1 &
    DISPLAY=":${_dnum}"
    export DISPLAY

    # 等 X socket 出现（不用 xdpyinfo，那是 x11-utils 里的，镜像没装）
    _i=0
    while [ "$_i" -lt 100 ]; do
        [ -S "/tmp/.X11-unix/X${_dnum}" ] && break
        _i=$((_i + 1))
        sleep 0.1
    done
    if [ ! -S "/tmp/.X11-unix/X${_dnum}" ]; then
        echo "[vnc] Xvfb 10 秒内没起来，日志尾巴：" >&2
        tail -n 20 /tmp/xvfb.log >&2 2>/dev/null || true
        echo "[vnc] 继续启动后端；录制功能将不可用。" >&2
        return 0
    fi
    echo "[vnc] Xvfb 已就绪 DISPLAY=$DISPLAY 分辨率 $_screen"

    # 窗口管理器：没有 WM 时 Chromium 窗口不会被正确置顶/调整大小，
    # 录制时经常出现窗口跑到可见区域外、目标元素点不到。
    if command -v fluxbox >/dev/null 2>&1; then
        fluxbox >/tmp/fluxbox.log 2>&1 &
    fi

    command -v x11vnc >/dev/null 2>&1 || { echo "[vnc] 没装 x11vnc，只有虚拟屏幕、无法远程观看" >&2; return 0; }

    # VNC 口令。注意 VNC 协议的认证只取前 8 个字符（DES 8 字节密钥），
    # 生成更长的没有意义、反而会让人误以为很强。所以：
    #   - 口令本身固定 8 位；
    #   - x11vnc 只监听 127.0.0.1（-localhost），5900 不出容器；
    #   - 对外只暴露 noVNC 的 6080，并且默认仍然只绑宿主机回环。
    # 真要对公网开 6080，请在它前面放一层带认证的反向代理，别指望 VNC 口令。
    _vnc_pass_file="${VNC_PASSWORD_FILE:-/app/backend/.secrets/vnc_password}"
    if [ -n "${VNC_PASSWORD:-}" ]; then
        _vnc_pass="$VNC_PASSWORD"
        echo "[vnc] 使用 .env 里显式给的 VNC_PASSWORD（只有前 8 个字符生效）"
    elif [ -s "$_vnc_pass_file" ]; then
        _vnc_pass=$(cat "$_vnc_pass_file")
        echo "[vnc] 复用 $_vnc_pass_file 里的口令"
    else
        mkdir -p "$(dirname "$_vnc_pass_file")" 2>/dev/null || true
        _vnc_pass=$(python -c "import secrets,string; a=string.ascii_letters+string.digits; print(''.join(secrets.choice(a) for _ in range(8)))")
        if (umask 077; printf '%s\n' "$_vnc_pass" > "$_vnc_pass_file") 2>/dev/null; then
            echo "[vnc] 已随机生成 VNC 口令并写入 $_vnc_pass_file"
            echo "[vnc] 在宿主机上看：cat backend/.secrets/vnc_password"
        else
            echo "[vnc] 写不进 $_vnc_pass_file，本次用临时口令（重启会变）" >&2
        fi
    fi
    # 口令不打印到日志：日志经常被整段贴到聊天/工单里
    x11vnc -storepasswd "$_vnc_pass" /tmp/.vncpasswd >/dev/null 2>&1
    x11vnc -display "$DISPLAY" -rfbauth /tmp/.vncpasswd -rfbport 5900 \
        -localhost -forever -shared -noxdamage -quiet >/tmp/x11vnc.log 2>&1 &

    if command -v websockify >/dev/null 2>&1 && [ -d /usr/share/novnc ]; then
        _vnc_web_port="${RECORDER_VNC_PORT:-6080}"
        # 容器内绑 0.0.0.0；对宿主机暴露到哪个地址由 compose 的 ports 决定
        websockify --web=/usr/share/novnc "0.0.0.0:${_vnc_web_port}" \
            localhost:5900 >/tmp/websockify.log 2>&1 &
        echo "[vnc] noVNC 已开在容器 ${_vnc_web_port} 端口，浏览器打开宿主机的同名端口即可"
    else
        echo "[vnc] 没装 websockify/novnc，只能用原生 VNC 客户端连（5900 未对外暴露）" >&2
    fi
}

if [ "${ENABLE_RECORDER_VNC:-false}" = "true" ]; then
    start_recorder_display
else
    echo "[vnc] ENABLE_RECORDER_VNC=false，不启动虚拟显示器（录制默认在使用者本机进行）"
fi

if [ "$#" -gt 0 ]; then
    # 显式给了命令就直接执行（用来跑 pytest、alembic、迁移脚本等）
    exec "$@"
fi

if [ "${RUN_MIGRATIONS:-true}" = "true" ]; then
    n=0
    max=${MIGRATION_RETRIES:-12}
    until alembic upgrade head; do
        n=$((n + 1))
        if [ "$n" -ge "$max" ]; then
            echo "[fatal] alembic upgrade head 连续失败 ${max} 次，放弃启动。" >&2
            echo "[fatal] 先自查：DATABASE_URL 是否指向 mysql 服务名、库是否已建、账号权限是否够。" >&2
            exit 1
        fi
        echo "[wait] 数据库未就绪或迁移未完成，5 秒后重试（${n}/${max}）…" >&2
        sleep 5
    done
    echo "[ok] alembic upgrade head 完成"
else
    echo "[skip] RUN_MIGRATIONS=false，跳过 alembic；表结构将由启动时的 create_all 兜底"
fi

exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-3088}"
