#!/usr/bin/env bash
# Prism 本地依赖一键还原（删 venv / node_modules 后用）。
#
# 为什么仓库里没有 venv 和 frontend/node_modules：
#   它们是可再生依赖（约 1.3G），不进 git、不占仓库体积。
#   需要本地直接跑（非 Docker）时执行本脚本，依据 requirements.txt /
#   package-lock.json 原样还原，结果与删除前完全一致。
#
# 更省事的方式是不还原、直接用 Docker：
#   docker compose up -d --build        （见 docker-compose.yml）
#   # Debian 服务器：docker compose -f docker-compose.debian.yml up -d --build
#
# 用法：
#   bash scripts/restore-deps.sh            # 还原后端 + 前端
#   bash scripts/restore-deps.sh backend    # 只还原后端
#   bash scripts/restore-deps.sh frontend   # 只还原前端
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$(pwd)"
WHAT="${1:-all}"

PY="${PYTHON:-python}"
command -v "$PY" >/dev/null 2>&1 || PY=python3

restore_backend() {
    echo "[backend] 创建 venv 并安装依赖…"
    if [ ! -d "$ROOT/venv" ]; then
        "$PY" -m venv "$ROOT/venv"
    fi
    # Windows(Git Bash) 用 Scripts/，Linux/mac 用 bin/
    if [ -x "$ROOT/venv/Scripts/python.exe" ]; then
        VENV_PY="$ROOT/venv/Scripts/python.exe"
    else
        VENV_PY="$ROOT/venv/bin/python"
    fi
    "$VENV_PY" -m pip install --upgrade pip
    "$VENV_PY" -m pip install -r "$ROOT/backend/requirements.txt"
    echo "[backend] 完成。"
}

restore_frontend() {
    echo "[frontend] npm ci（按 package-lock.json 精确还原）…"
    cd "$ROOT/frontend"
    if [ -f package-lock.json ]; then
        npm ci
    else
        npm install
    fi
    cd "$ROOT"
    echo "[frontend] 完成。"
}

case "$WHAT" in
    backend)  restore_backend ;;
    frontend) restore_frontend ;;
    all)      restore_backend; restore_frontend ;;
    *) echo "用法: bash scripts/restore-deps.sh [all|backend|frontend]"; exit 1 ;;
esac

echo
echo "依赖已还原。后端启动见 start.bat，前端：cd frontend && npm run dev"
