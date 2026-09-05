#!/usr/bin/env bash
# 生成服务器用的 .env：强随机口令 + 对外绑定，然后打印防火墙与自检命令。
#
# 用法（在仓库根目录，服务器上跑）：
#     bash scripts/gen-server-env.sh                # 只生成 .env
#     bash scripts/gen-server-env.sh 203.0.113.7    # 顺带打印只放行这个 IP 的防火墙命令
#
# 设计上的三条硬规矩：
#   1. **已存在的 .env 一律不动**。SECRET_KEY 一换，库里加密的 LLM API Key 和被测库
#      口令就全部解不开，只能在界面上重填。要重新生成请自己先改名备份。
#   2. 口令只用字母和数字。它们要进 DATABASE_URL、进 compose 的 healthcheck 命令行，
#      还要被 compose 的 ${} 插值扫一遍 —— 带 $ # ' " @ : / 的口令会在这三处任意一处炸掉。
#   3. 生成的口令不打印到屏幕上。终端回滚、录屏、贴日志都会漏。要看用最后打印的 grep 命令。
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$(pwd)"
ENV_FILE="$ROOT/.env"
ALLOW_IP="${1:-}"

rand_alnum() {
    # 从 /dev/urandom 取指定长度的字母数字。不依赖 openssl，CentOS 最小安装也有。
    local n="$1" out=""
    out=$(LC_ALL=C tr -dc 'A-Za-z0-9' < /dev/urandom 2>/dev/null | head -c "$n") || true
    if [ "${#out}" -ne "$n" ]; then
        echo "[fatal] 随机口令生成失败（/dev/urandom 读不到？）" >&2
        exit 1
    fi
    printf '%s' "$out"
}

if [ -e "$ENV_FILE" ]; then
    echo "[skip] $ENV_FILE 已存在，不覆盖。"
    echo
    echo "  想保留现有密钥 → 什么都不用做，直接 docker-compose up -d。"
    echo "  确实要重新生成 → 先备份再删："
    echo "      cp .env .env.bak.\$(date +%Y%m%d%H%M%S) && rm .env && bash scripts/gen-server-env.sh ${ALLOW_IP:-<你的IP>}"
    echo "      ⚠ 换 SECRET_KEY 等于放弃库里所有已加密的 API Key 与被测库口令。"
    exit 0
fi

echo "[1/3] 生成强随机口令…"
if command -v openssl >/dev/null 2>&1; then
    SECRET_KEY="$(openssl rand -hex 32)"   # 64 个十六进制字符 = 256 位
else
    SECRET_KEY="$(rand_alnum 64)"
fi
MYSQL_ROOT_PASSWORD="$(rand_alnum 24)"
MYSQL_PASSWORD="$(rand_alnum 24)"
ADMIN_INIT_PASSWORD="$(rand_alnum 16)"
# VNC 协议的认证只取前 8 个字符（DES 8 字节密钥），生成更长的没有意义。
VNC_PASSWORD="$(rand_alnum 8)"

echo "[2/3] 写入 $ENV_FILE（权限 600）…"
# 先建空文件再收权限，避免内容在 600 之前有一瞬间是可读的
: > "$ENV_FILE"
chmod 600 "$ENV_FILE"
cat > "$ENV_FILE" <<EOF
# 由 scripts/gen-server-env.sh 于 $(date '+%Y-%m-%d %H:%M:%S') 生成。
# 权限 600，别提交、别外传。删掉这个文件等于弄丢下面的 SECRET_KEY。

# ── 加密与登录 ────────────────────────────────────────────────────────────
# SECRET_KEY 同时用于 JWT 签名和 core/crypto 的 Fernet 派生。
# ⚠ 一旦更换：库里 llm_configs.api_key 和被测库口令全部解不开，只能重填。
# ⚠ 从别的机器迁过来的库：把原来那台的 SECRET_KEY 抄到这里，别用这个新生成的。
SECRET_KEY=$SECRET_KEY

# 首个管理员（用户名 admin）的初始口令。只在数据库为空、第一次启动时写入。
ADMIN_INIT_PASSWORD=$ADMIN_INIT_PASSWORD

# ── MySQL ────────────────────────────────────────────────────────────────
# ⚠ 只在**数据卷第一次初始化**时生效。如果这台机器之前已经用默认口令
#   docker-compose up 过一次，口令早就写进卷里了，改这里不会生效，后端会连不上。
#   两条出路：① 清掉数据卷重来（会丢数据）：docker-compose down -v
#             ② 保留数据，进容器改口令：
#                docker-compose exec mysql mysql -uroot -p<旧root口令> \\
#                  -e "ALTER USER 'atp'@'%' IDENTIFIED BY '$MYSQL_PASSWORD';"
MYSQL_ROOT_PASSWORD=$MYSQL_ROOT_PASSWORD
MYSQL_PASSWORD=$MYSQL_PASSWORD

# ── 对外访问 ──────────────────────────────────────────────────────────────
# 0.0.0.0 = 前端 3066 监听所有网卡，你的笔记本才连得上。
# MySQL 3306 与后端 3088 不受这个变量影响，永远只绑 127.0.0.1。
BIND_HOST=0.0.0.0

# ── 服务器录制（noVNC，默认关）────────────────────────────────────────────
# 录制默认在使用者自己的电脑上进行（页面里选「我的电脑」），服务器不起 Xvfb/noVNC，
# 6080 也不映射。下面这个口令只在你打开服务器录制时才用得上：
# ENABLE_RECORDER_VNC=true + 构建参数 WITH_RECORDER_VNC=true + 放开 6080 端口映射。
VNC_PASSWORD=$VNC_PASSWORD
EOF

echo "[3/3] 完成。"
echo
echo "生成了这些（值没有打印出来，要看请用下面的命令）："
echo "    SECRET_KEY / MYSQL_ROOT_PASSWORD / MYSQL_PASSWORD / ADMIN_INIT_PASSWORD / VNC_PASSWORD"
echo
echo "登录平台要用的 admin 口令："
echo "    grep '^ADMIN_INIT_PASSWORD=' .env"
echo "（服务器录制默认关闭；开了才需要 noVNC 口令：grep '^VNC_PASSWORD=' .env）"
echo
echo "────────────────────────────────────────────────────────────────────────"
echo "防火墙：只放行你自己的 IP"
echo "────────────────────────────────────────────────────────────────────────"
IP_SHOW="${ALLOW_IP:-<你的公网IP>}"
cat <<EOF
⚠ 先说清楚一件事：Docker 发布端口时自己往 iptables 里插 DNAT + FORWARD 规则，
  这些流量**走不到 firewalld 的 INPUT 链**。也就是说单纯

      firewall-cmd --add-port=3066/tcp        # ← 这条对容器端口没有过滤作用

  既不会让它变得可访问，也拦不住别人 —— 端口从发布那一刻起对所有能路由到这台机器
  的人都是开的。要真正限制来源，规则必须挂在 Docker 自己都要先过的 DOCKER-USER 链上。

用 firewalld 的 direct 规则写进 DOCKER-USER（重启后仍生效）：

    sudo firewall-cmd --permanent --direct --add-rule ipv4 filter DOCKER-USER 0 \\
        -p tcp --dport 3066 '!' -s $IP_SHOW -j DROP
    # 如果你另外打开了服务器录制（6080），再给 6080 加一条一样的规则
    sudo firewall-cmd --reload

    注意：reload 时 docker 必须是运行状态，否则 DOCKER-USER 链还不存在、规则会加不上。
    docker 重启后请再 firewall-cmd --reload 一次。

自检（在服务器上跑，应能看到刚加的 DROP 规则）：

    sudo iptables -S DOCKER-USER
    sudo ss -ltnp | grep 3066            # 应显示 0.0.0.0:3066

更省心的替代方案（不开任何对外端口）：把 .env 里的 BIND_HOST 删掉恢复只绑回环，
从你的笔记本做 SSH 隧道，然后访问 http://127.0.0.1:3066：

    ssh -N -L 3066:127.0.0.1:3066 <用户名>@<服务器IP>

  录制不需要这个端口：它在使用者自己的电脑上进行，脚本回传走的就是 3066。
EOF
echo
echo "接下来："
echo "    docker-compose up -d --build     # 首次构建 5~15 分钟（要下 Chromium 约 155 MB）"
echo "    docker-compose logs -f backend    # 看迁移与服务启动日志"
