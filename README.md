# Prism —— API 自动化测试平台

单机编排：MySQL 8 + FastAPI 后端 + Next.js 前端。

## 快速开始（Docker，零配置）

### 前提

- Docker 20.10+ / Docker Compose v2
- git

### 1. 拉取项目

```bash
git clone https://github.com/Avoideris/Prism.git
cd Prism
```

### 2. 启动

```bash
docker compose up -d
```

首次会自动构建镜像：后端约 5~15 分钟（含 Chromium），前端约 2 分钟。之后启动秒级。

### 3. 访问

浏览器打开 http://localhost:3066 ，账号 `admin`，密码 `admin123`。

> 默认所有端口只绑 127.0.0.1，仅本机可访问。

## 服务器部署（对外访问）

```bash
# 1. 生成强口令并写好 .env（强 SECRET_KEY / MySQL 口令 / admin 口令）
bash scripts/gen-server-env.sh

# 2. 对外绑定前端端口
echo "BIND_HOST=0.0.0.0" >> .env

# 3. 启动
docker compose up -d
```

然后浏览器访问 http://<服务器IP>:3066 。

> ⚠ 对外前请用防火墙只放行自己的 IP；MySQL 3306 与后端 3088 永远只绑回环，不会跟着对外。

## 免构建部署（拉 GHCR 预构建镜像）

不想在服务器 build（省 5~15 分钟）、或想快速起一套：直接拉 GitHub Container Registry 上构建好的镜像，**无需 clone 代码、无需构建**。

```bash
mkdir -p ~/prism && cd ~/prism

# 1. 只下载 compose 文件（不用 clone 整个仓库）
curl -fsSL -o docker-compose.yml https://raw.githubusercontent.com/Avoideris/Prism/main/docker-compose.yml

# 2. 写 .env：指定拉 GHCR 镜像（关键）
cat > .env <<'EOF'
BACKEND_IMAGE=ghcr.io/avoideris/prism-backend:latest
FRONTEND_IMAGE=ghcr.io/avoideris/prism-frontend:latest
BIND_HOST=0.0.0.0
SECRET_KEY=改成你自己的随机长字符串
EOF

# 3. 一键启动（自动拉镜像，免构建、免登录）
docker compose up -d
```

访问 http://<服务器IP>:3066 ，账号 `admin` / 密码 `admin123`。

> ⚠ `SECRET_KEY` 必填（`openssl rand -hex 32` 生成）；留空则每次重启密钥会变，库里已加密的 API Key / 被测库密码解不开。
>
> 改端口在 `.env` 里加 `FRONTEND_HOST_PORT` / `BACKEND_HOST_PORT` / `MYSQL_HOST_PORT`；生产建议同时设 `MYSQL_ROOT_PASSWORD` / `MYSQL_PASSWORD`。


## 配置说明

`docker compose up -d` 不需要任何 `.env` —— 每项都有开箱默认值，SECRET_KEY 由后端入口自动生成并持久化。

要改默认值（端口 / 口令 / LLM / 镜像源）时：

```bash
cp .env.docker.example .env
# 按注释逐项编辑 .env
```

每个变量不填时走什么默认值，见 `.env.docker.example` 的逐项注释。

## 常用命令

```bash
docker compose ps                    # 容器状态
docker compose logs -f backend       # 后端日志
docker compose logs -f frontend      # 前端日志
docker compose down                  # 停止（保留数据）
docker compose down -v               # 停止并删除数据卷（慎）
```

## 数据与密钥（勿删）

- MySQL 数据：`mysql-data` 命名卷
- 上传文件 / 报告 / 技能：`backend/uploads`、`backend/reports_output`（bind mount）
- SECRET_KEY：留空时自动生成并存 `backend/.secrets/secret_key`
  - ⚠ 删了等于换密钥，库里已加密的 API Key / 被测库密码全部解不开，只能界面上重填

## 镜像源

基础镜像默认走国内镜像站 `docker.m.daocloud.io/library/`。若 Docker 能直连 Docker Hub，在 `.env` 写 `IMAGE_PREFIX=`（留空）即可切回官方源。
