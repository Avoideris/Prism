#!/usr/bin/env bash
# 在 Linux 服务器上构建 Prism 镜像并推送到阿里云 ACR。
#
# 为什么需要这个脚本（而不是直接 docker compose build）：
#   1. compose 里的 backend / frontend 只有 build: 没有 image:，构建出来叫
#      prism-backend / prism-frontend（项目名取自目录名）。推 ACR 必须先 docker tag
#      成带完整 registry 前缀的名字，否则 docker push 会当成 Docker Hub 仓库去推。
#   2. compose 还有一个 perf-worker，build context 同样是 ./backend。直接
#      `docker compose build` 会把那份将近同样的镜像再造一遍（含 Chromium，多花十几分钟）。
#      所以这里显式只构建 backend frontend 两个服务。
#   3. 标签要能追溯到源码。本机有 202 个未提交改动，纯 commit 哈希会骗人，
#      所以带 -dirty 后缀（由 .image-tag 带过来，见下）。
#
# 用法（在服务器上，仓库根目录）：
#   docker login registry.cn-hangzhou.aliyuncs.com          # 先登录，只需一次
#   ACR_REGISTRY=registry.cn-hangzhou.aliyuncs.com/你的命名空间 bash scripts/build-push-acr.sh
#
# 可选环境变量：
#   IMAGE_TAG        覆盖标签；默认读仓库根的 .image-tag，没有就退回 git，最后 latest
#   ALSO_LATEST=1    同时推一份 :latest（默认只推精确标签，避免 latest 被悄悄改写）
#   WITH_CHROMIUM    默认 true。设 false 可省十几分钟构建，代价是 UI 用例会 skipped
#   PUSH=0           只构建和打标签，不推送（想先本地验证时用）

set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$(pwd)"

die() { echo "[fatal] $*" >&2; exit 1; }
log() { echo "[build-push] $*"; }

# ── 前置检查：把能提前失败的都提前失败，别等构建 15 分钟后才报错 ──────────────

[ -n "${ACR_REGISTRY:-}" ] || die "必须设 ACR_REGISTRY，例如
    ACR_REGISTRY=registry.cn-hangzhou.aliyuncs.com/myns bash scripts/build-push-acr.sh"

# 末尾斜杠会拼出 registry//repo 这种非法名字，统一削掉
ACR_REGISTRY="${ACR_REGISTRY%/}"

# ACR 的命名空间是必需的一层：registry.cn-x.aliyuncs.com/命名空间/仓库名。
# 只给到域名就 push 会失败在服务端，报错很难懂，所以这里先拦。
case "$ACR_REGISTRY" in
    */*) : ;;
    *) die "ACR_REGISTRY 缺少命名空间。要 registry.cn-hangzhou.aliyuncs.com/myns 这种两段式，
     当前只给了：$ACR_REGISTRY" ;;
esac

command -v docker >/dev/null 2>&1 || die "服务器上没有 docker"
docker info >/dev/null 2>&1 || die "docker 守护进程连不上（没起？当前用户不在 docker 组？）"

# compose v2 是子命令，v1 是独立二进制，两种都兼容
if docker compose version >/dev/null 2>&1; then
    COMPOSE=(docker compose)
elif command -v docker-compose >/dev/null 2>&1; then
    COMPOSE=(docker-compose)
else
    die "找不到 docker compose（v2 子命令和 v1 二进制都没有）"
fi

[ -f "$ROOT/docker-compose.yml" ] || die "当前目录不像 Prism 仓库根：没有 docker-compose.yml（cwd=$ROOT）"
[ -f "$ROOT/backend/Dockerfile" ] || die "缺 backend/Dockerfile"
[ -f "$ROOT/frontend/Dockerfile" ] || die "缺 frontend/Dockerfile"

# frontend 的 rewrites 在构建期烧进 .next/routes-manifest.json，node_modules 又必须
# 由容器内 npm ci 重建（宿主机编译的二进制平台不兼容）。如果传上来的目录里混进了
# 这两样，.dockerignore 会挡住，但仍然提醒一句，免得有人以为传漏了。
[ -d "$ROOT/frontend/node_modules" ] && log "提示：frontend/node_modules 存在，会被 .dockerignore 排除（容器内重建，这是对的）"

# ── 标签解析：精确标签必须能追溯到源码状态 ────────────────────────────────────

if [ -n "${IMAGE_TAG:-}" ]; then
    TAG="$IMAGE_TAG"
    TAG_SRC="环境变量 IMAGE_TAG"
elif [ -f "$ROOT/.image-tag" ]; then
    # 打包时在本机生成，因为服务器上通常没有 .git（我们传的是工作树而不是 clone）
    # 读失败（被删、权限不对）要给干净的错误，不能漏出裸的 bash 重定向报错
    TAG="$(tr -d ' \t\r\n' < "$ROOT/.image-tag" 2>/dev/null)" \
        || die ".image-tag 存在但读不出来（权限？被同时删掉？）：$ROOT/.image-tag"
    TAG_SRC=".image-tag 文件"
elif git -C "$ROOT" rev-parse --short HEAD >/dev/null 2>&1; then
    TAG="$(git -C "$ROOT" rev-parse --short HEAD)"
    [ -n "$(git -C "$ROOT" status --porcelain)" ] && TAG="${TAG}-dirty"
    TAG_SRC="本地 git"
else
    TAG="latest"
    TAG_SRC="兜底默认值"
fi

[ -n "$TAG" ] || die "标签解析成了空值（来源：$TAG_SRC）"

# Docker 标签只允许 [A-Za-z0-9_.-]，且不能以 . 或 - 开头。哈希+dirty 天然合法，
# 但 IMAGE_TAG 是人手输的，这里挡一下，否则错误会出现在 push 阶段。
case "$TAG" in
    [.-]*) die "标签不能以 . 或 - 开头：$TAG" ;;
    *[!A-Za-z0-9_.-]*) die "标签含非法字符（只允许字母数字和 _ . -）：$TAG" ;;
esac

ARCH="$(uname -m)"
log "服务器架构 $ARCH ｜ 标签 $TAG（来源：$TAG_SRC）｜ 仓库前缀 $ACR_REGISTRY"

# 镜像跨架构不能混用。x86 服务器上构建给 x86 部署是常态，这里只提示不阻断。
case "$ARCH" in
    x86_64|amd64) : ;;
    *) log "注意：这是 $ARCH，构建出来的镜像只能在同架构机器上跑（x86 服务器拉不动）" ;;
esac

BACKEND_LOCAL="prism-backend"
FRONTEND_LOCAL="prism-frontend"
BACKEND_REMOTE="$ACR_REGISTRY/prism-backend"
FRONTEND_REMOTE="$ACR_REGISTRY/prism-frontend"

# ── 构建 ─────────────────────────────────────────────────────────────────────
# 显式 -p prism 固定项目名：否则项目名跟着目录名走，目录一改镜像名就变，
# 后面 docker tag 就找不到源镜像了。

export WITH_CHROMIUM="${WITH_CHROMIUM:-true}"
log "开始构建 backend frontend（WITH_CHROMIUM=$WITH_CHROMIUM，装 Chromium 时后端约 5~15 分钟）"

"${COMPOSE[@]}" -p prism build backend frontend \
    || die "构建失败。常见原因：基础镜像拉不动（改根目录 .env 的 IMAGE_PREFIX）、
     pip/npm 源不通（PIP_INDEX_URL / NPM_REGISTRY）、磁盘满（docker system df 看看）"

# 构建确实产出了预期名字的镜像再往下走，不然 tag 会报一个含糊的 "No such image"
for img in "$BACKEND_LOCAL" "$FRONTEND_LOCAL"; do
    docker image inspect "$img" >/dev/null 2>&1 \
        || die "构建后找不到镜像 $img。用 docker images | grep prism 看看实际叫什么
     （项目名可能被 COMPOSE_PROJECT_NAME 或 .env 改过）"
done

# ── 打标签 ───────────────────────────────────────────────────────────────────

log "打标签 -> $BACKEND_REMOTE:$TAG"
docker tag "$BACKEND_LOCAL" "$BACKEND_REMOTE:$TAG"
log "打标签 -> $FRONTEND_REMOTE:$TAG"
docker tag "$FRONTEND_LOCAL" "$FRONTEND_REMOTE:$TAG"

if [ "${ALSO_LATEST:-0}" = "1" ]; then
    docker tag "$BACKEND_LOCAL" "$BACKEND_REMOTE:latest"
    docker tag "$FRONTEND_LOCAL" "$FRONTEND_REMOTE:latest"
    log "另打了 :latest"
fi

# ── 推送 ─────────────────────────────────────────────────────────────────────

if [ "${PUSH:-1}" = "0" ]; then
    log "PUSH=0，跳过推送。本地已就绪的镜像："
    docker images --filter "reference=$ACR_REGISTRY/prism-*" \
        --format '  {{.Repository}}:{{.Tag}}  {{.Size}}'
    exit 0
fi

push_one() {
    local ref="$1"
    log "推送 $ref"
    docker push "$ref" || die "推送 $ref 失败。检查：
     1) 登录了吗   docker login ${ACR_REGISTRY%%/*}
     2) 命名空间对吗、ACR 里建过这个仓库吗（个人版需要先在控制台建仓库）
     3) 账号有这个命名空间的写权限吗"
}

push_one "$BACKEND_REMOTE:$TAG"
push_one "$FRONTEND_REMOTE:$TAG"
if [ "${ALSO_LATEST:-0}" = "1" ]; then
    push_one "$BACKEND_REMOTE:latest"
    push_one "$FRONTEND_REMOTE:latest"
fi

# ── 结果 ─────────────────────────────────────────────────────────────────────

echo
log "完成。镜像存放地址（这就是你要的地址）："
echo "    $BACKEND_REMOTE:$TAG"
echo "    $FRONTEND_REMOTE:$TAG"
echo
log "别的机器拉取："
echo "    docker pull $BACKEND_REMOTE:$TAG"
echo "    docker pull $FRONTEND_REMOTE:$TAG"
echo
log "本地摘要（digest 是这次推送的唯一凭据，比标签可靠）："
docker images --digests --filter "reference=$ACR_REGISTRY/prism-*" \
    --format '  {{.Repository}}:{{.Tag}}  {{.Digest}}  {{.Size}}'
