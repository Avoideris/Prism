#!/bin/sh
# Prism 后端容器入口。
#
# 做四件事：备密钥 → 等库 → 迁库 → 起服务。
#   0. SECRET_KEY 没给就随机生成一次并持久化（见下方代码块），保证零参数 up -d 也起得来。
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
