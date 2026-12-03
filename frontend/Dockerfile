# syntax=docker/dockerfile:1
# Prism 前端镜像（Next.js 14）。
#
# 为什么是"带完整 node_modules"而不是 standalone：
#   next.config.js 里没有 output: 'standalone'（只有 distDir），所以没有自包含产物可拷，
#   运行期必须有 node_modules + .next 两份东西。想瘦身就先给 next.config.js 加 standalone，
#   那是产品配置改动，这里不擅自改。
#
# 关于后端地址（这里有个坑，实测过）：
#   浏览器端用的是相对路径 /api/v1，不读任何 NEXT_PUBLIC_*；所有到后端的流量靠
#   next.config.js 的 5 条 rewrites 代理（/api、/allure-reports、/html-reports、
#   /perf-reports、/uploads）。
#
#   坑在于：rewrites 的 destination 是**构建期就烧进 .next/routes-manifest.json** 的，
#   不是运行期求值。实测：用 127.0.0.1:3088 构建、再用 NEXT_PUBLIC_API_URL=127.0.0.1:4099
#   起 next start，请求 /api/v1/ping 照样打到了 3088，4099 上的探针一个请求都没收到。
#   所以它必须是 build arg；只在运行期注入是无效的。
#
#   直接后果：改后端地址要重新构建前端镜像（docker compose build frontend），
#   光 restart 没用。
#   Docker 里必须是 http://backend:3088（容器服务名），不能是 127.0.0.1 —— 那是前端容器自己。
#
# 构建（在 frontend/ 目录下）：
#   docker build -t prism-frontend .

# 基础镜像默认走国内镜像站（实测本机直连 registry-1.docker.io 不通；
# daocloud 那个是 Docker Hub 的拉取缓存代理，不是重打包的镜像）。
# 直连官方：--build-arg IMAGE_PREFIX=
ARG IMAGE_PREFIX=docker.m.daocloud.io/library/

# ---------- 构建阶段 ----------
# 钉死 -bookworm-slim 而不是浮动的 node:20-slim：实测两者当前 digest 相同
# （sha256:2cf067cfed83…），但 node:20-trixie-slim 已经存在，浮动 tag 随时会跳到
# Debian 13。这里没有 apt 安装所以风险不像后端那么大，钉住只是为了可复现。
# 注意 node 的 tag 顺序是 20-bookworm-slim，不是 20-slim-bookworm（后者 403）。
FROM ${IMAGE_PREFIX}node:20-bookworm-slim AS builder

WORKDIR /app

# 默认用官方 npm 源（实测直连 0.77s 可用）。要换镜像：
#   --build-arg NPM_REGISTRY=https://registry.npmmirror.com
ARG NPM_REGISTRY=
RUN if [ -n "$NPM_REGISTRY" ]; then npm config set registry "$NPM_REGISTRY"; fi

# devDependencies 在这一层是必需的：tailwindcss / postcss / typescript 都是构建期依赖
COPY package.json package-lock.json ./
RUN npm ci --legacy-peer-deps

COPY . .

# 后端地址必须在构建时就定下来：rewrites 会被烧进 routes-manifest.json（见文件头说明）
ARG NEXT_PUBLIC_API_URL=http://backend:3088
ENV NEXT_PUBLIC_API_URL=$NEXT_PUBLIC_API_URL

# distDir 在镜像里固定成 .next。
# next.config.js 的默认值按 NODE_ENV 分流（生产 → .next-prod），那是为了本机：dev server
# 占着 .next 时裸跑 npm run build 会把它清空。容器里没有 dev server，产物路径越简单越好，
# 所以显式钉回 .next —— 下面 COPY 的路径和运行阶段的 next start 都依赖这一行。
ENV NEXT_DIST_DIR=.next
RUN echo "构建期后端地址 = $NEXT_PUBLIC_API_URL" && npm run build

# 构建完把 devDependencies 剪掉，只留运行期需要的那份 node_modules
RUN npm prune --omit=dev

# ---------- 运行阶段 ----------
FROM ${IMAGE_PREFIX}node:20-bookworm-slim

ENV NODE_ENV=production
# 与构建阶段同一个值：next start 会再加载一次 next.config.js，不钉住的话
# NODE_ENV=production 会让它去找 .next-prod，而镜像里拷进来的是 .next。
ENV NEXT_DIST_DIR=.next
# 运行期也带上同一个值：next start 启动时还会加载一次 next.config.js。
# 注意这只是保持一致，真正决定 rewrites 去向的是构建期那个 ARG（实测结论，见文件头）。
ARG NEXT_PUBLIC_API_URL=http://backend:3088
ENV NEXT_PUBLIC_API_URL=$NEXT_PUBLIC_API_URL

# 非 root 运行。前端这边没有 bind mount、运行期也不写文件（next start 只读 .next），
# 所以降权零障碍——但同一套 uid/gid 与后端保持一致，运维排查时少一个变量。
# node 官方镜像自带 uid=1000 的 node 用户，这里仍显式建 10001：两个镜像用同一个
# 数字，`docker top` / 宿主 ps 里看到的属主就是同一个，不必再对照哪个容器是哪个。
ARG APP_UID=10001
ARG APP_GID=10001
RUN set -eux; \
    groupadd --gid "$APP_GID" appuser; \
    useradd --uid "$APP_UID" --gid "$APP_GID" --create-home --shell /usr/sbin/nologin appuser

WORKDIR /app

# next start 需要这四样：依赖、构建产物、静态资源、配置（rewrites 在里面）
COPY --from=builder --chown=appuser:appuser /app/node_modules ./node_modules
COPY --from=builder --chown=appuser:appuser /app/.next ./.next
COPY --from=builder --chown=appuser:appuser /app/public ./public
COPY --from=builder --chown=appuser:appuser /app/package.json ./package.json
COPY --from=builder --chown=appuser:appuser /app/next.config.js ./next.config.js

# next start 会往 .next 里写编译缓存，所以这份产物必须归 appuser 所有（上面的
# --chown 已保证）。切 USER 放在所有 COPY 之后：之前的层还需要 root 写 /app。
USER appuser

# 3066 是写死在 package.json 的 "start": "next start -p 3066" 里的，
# 改端口要同时改那一行，光改环境变量不生效。
EXPOSE 3066

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD node -e "require('http').get('http://127.0.0.1:3066/',r=>process.exit(r.statusCode<500?0:1)).on('error',()=>process.exit(1))"

CMD ["npm", "run", "start"]
