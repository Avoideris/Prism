# syntax=docker/dockerfile:1
# Prism 后端镜像。
#
# 三条不是风格问题的约束（改了会坏功能）：
#   1. WORKDIR 必须落在 /app/backend —— UPLOAD_DIR=./uploads、reports_output/{allure,html,perf}
#      全是相对 CWD 的路径。CWD 一漂，上传文件和报告就写到别处，前端 /uploads/* 代理立刻 404。
#   2. 启动命令不带 --workers（见 docker-entrypoint.sh）—— 多进程会让 SSE 执行日志串流
#      （没接 Redis 背板时），而且进程内的定时任务调度循环会每个进程各触发一遍。
#   3. ddddocr / quickjs / dmPython 默认不装 —— 这三个在 Linux 上不一定有现成 wheel，
#      而代码对它们全是探测式降级（未装时诚实报"未安装 xxx"并跳过），不装不影响主流程。
#      要用就 --build-arg WITH_OCR=true / WITH_QUICKJS=true / WITH_DAMENG=true。
#
# 构建（在 backend/ 目录下）：
#   docker build -t prism-backend .
#   docker build -t prism-backend --build-arg WITH_OCR=true .            # 需要验证码识别
#   docker build -t prism-backend --build-arg WITH_CHROMIUM=false .      # 不需要 UI 用例执行，省 ~500MB
#   docker build -t prism-backend --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple .
# 基础镜像默认走国内镜像站（实测本机直连 registry-1.docker.io 不通；
# daocloud 那个是 Docker Hub 的拉取缓存代理，不是重打包的镜像）。
# 直连官方：--build-arg IMAGE_PREFIX=
ARG IMAGE_PREFIX=docker.m.daocloud.io/library/
# 必须钉死 -bookworm（Debian 12），不能用浮动的 python:3.12-slim。
# 实测（走镜像站的 registry API 比 digest）：
#   python:3.12-slim         sha256:78387bc3881b…
#   python:3.12-slim-trixie  sha256:78387bc3881b…   ← 同一个！3.12-slim 现在是 Debian 13
#   python:3.12-slim-bookworm sha256:782412e85d0f…
# 而 playwright 1.42.0 的 hostPlatform.js 只认 debian 11 / debian 12：
# version==='13' 一个分支都不匹配，会掉到最后的 fallback 'ubuntu20.04'
# （isOfficiallySupportedPlatform=false），于是 `playwright install --with-deps`
# 会拿 Ubuntu 20.04 的包名去 Debian 13 上装（libasound2 在 trixie 已改名
# libasound2t64 之类）→ apt 装不上 → 构建直接失败。
FROM ${IMAGE_PREFIX}python:3.12-slim-bookworm

ARG WITH_OCR=false
ARG WITH_QUICKJS=false
ARG WITH_DAMENG=false
ARG WITH_CHROMIUM=true
# 实测本机直连 pypi.org 会卡死超时（清华源 1.2s 通），所以默认走清华源。
# 国外网络换回官方：--build-arg PIP_INDEX_URL=https://pypi.org/simple
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple

# Chromium 内核的下载源。默认留空 = playwright 官方 CDN（playwright.azureedge.net）。
# 实测（--noproxy 直连，取前 32MB）：官方 19.7 MB/s，npmmirror 27.8 MB/s，
# 官方够快所以默认不换。真遇到 CDN 抽风再换镜像：
#   --build-arg PLAYWRIGHT_DOWNLOAD_HOST=https://cdn.npmmirror.com/binaries/playwright
# 该镜像已核对本版本（playwright 1.42.0 → chromium rev 1105）文件存在：
#   builds/chromium/1105/chromium-linux.zip  200  154.7 MB
#   builds/ffmpeg/1009/ffmpeg-linux.zip      200    2.6 MB
ARG PLAYWRIGHT_DOWNLOAD_HOST=

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUTF8=1 \
    PYTHONIOENCODING=utf-8 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

# 运行期系统组件：
#   git      技能导入/更新就是 git clone --depth 1（产品功能，不是脚本）
#   unixodbc pyodbc 的运行时库（连被测 SQL Server 时用；驱动本身在 requirements 里）
#   tzdata   让 TZ 环境变量真生效（报告时间戳与定时任务都看本地时区）
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        git ca-certificates tzdata unixodbc \
    && rm -rf /var/lib/apt/lists/*

# ── 非 root 运行身份 ────────────────────────────────────────────────────────────
#
# 为什么必须有这一段：容器里跑的是**用户提供的代码**（前置脚本、导入的技能、UI 用例、
# 压测脚本）。以 root 跑意味着任何一次脚本逃逸都直接是容器内 root，配上内核提权漏洞
# 或误挂的 docker.sock 就能落到宿主 root。降权不能消除逃逸，但把"逃出去=拿到 root"
# 变成"逃出去=拿到一个只能写自己那几个目录的普通用户"。
#
# uid/gid 写死 10001 而不是让系统随机分配：三个 bind mount（uploads、reports_output、
# .secrets）的属主在**宿主**上，容器内的 uid 必须与宿主目录属主的数字一致才写得进去。
# 数字固定，已有部署才有一条确定的迁移命令可执行（见 docker-entrypoint.sh 的提示）。
ARG APP_UID=10001
ARG APP_GID=10001
RUN set -eux; \
    groupadd --gid "$APP_GID" appuser; \
    useradd --uid "$APP_UID" --gid "$APP_GID" --create-home --shell /usr/sbin/nologin appuser

WORKDIR /app/backend

COPY requirements.txt ./
# 编译工具链只在这一层出现，装完立刻卸掉，不留在镜像里。
# aiosqlite 是单独补的：requirements.txt 里漏了它（本机 venv 装了 0.20.0 所以一直没暴露），
# 不补的话任何 sqlite+aiosqlite 的 DATABASE_URL 在容器里都会直接起不来。
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends build-essential unixodbc-dev; \
    grep -vE '^[[:space:]]*(ddddocr|quickjs|dmPython)' requirements.txt > /tmp/req.txt; \
    if [ "$WITH_OCR" = "true" ]; then \
        apt-get install -y --no-install-recommends libgl1 libglib2.0-0; \
        echo 'ddddocr==1.6.1' >> /tmp/req.txt; \
    fi; \
    if [ "$WITH_QUICKJS" = "true" ]; then echo 'quickjs==1.19.4' >> /tmp/req.txt; fi; \
    if [ "$WITH_DAMENG" = "true" ]; then echo 'dmPython==2.5.38' >> /tmp/req.txt; fi; \
    pip install --index-url "$PIP_INDEX_URL" -r /tmp/req.txt; \
    pip install --index-url "$PIP_INDEX_URL" 'aiosqlite==0.20.0'; \
    apt-get purge -y --auto-remove build-essential unixodbc-dev; \
    rm -rf /var/lib/apt/lists/* /tmp/req.txt

# Chromium 内核：UI 用例执行必需。装到 /ms-playwright（PLAYWRIGHT_BROWSERS_PATH），
# 不放在 $HOME 里，换 USER 也能找到。--with-deps 会自己 apt 装浏览器的系统依赖
# （deb.debian.org 实测 0.32s 直连可用，不用换 apt 源）。
#
# 顺一句常见误解：playwright 的 Linux 支持是一等公民，不是没有 Linux 版。
# 它给 Linux 出的就是 builds/chromium/<rev>/chromium-linux.zip（本版本 154.7 MB），
# firefox/webkit 甚至按发行版分开出包（有 firefox-debian-12.zip / webkit-debian-12.zip，
# debian 12 就是 python:3.12-slim 的底），chromium 则是跨发行版通用包。
RUN set -eux; \
    if [ "$WITH_CHROMIUM" = "true" ]; then \
        if [ -n "$PLAYWRIGHT_DOWNLOAD_HOST" ]; then \
            echo "Chromium 下载源 = $PLAYWRIGHT_DOWNLOAD_HOST"; \
            export PLAYWRIGHT_DOWNLOAD_HOST; \
        else \
            echo "Chromium 下载源 = playwright 官方 CDN"; \
        fi; \
        python -m playwright install --with-deps chromium; \
        rm -rf /var/lib/apt/lists/*; \
    fi

# 中文字体：录制与执行都会打开中文站点，缺字体时整页是豆腐块（□□□），选择器与断言
# 跟着失准。它跟「哪条录制路」无关 —— 录制现在是服务端 headless chromium，同样要用。
# （WITH_CHROMIUM=true 时 playwright --with-deps 会顺带装一批字体，这里显式补上，
#   保证单独打开录制/执行时也不缺；apt 重复装是幂等的。）
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        fonts-wqy-zenhei \
        fonts-wqy-microhei; \
    rm -rf /var/lib/apt/lists/*
COPY --chown=appuser:appuser . .

# 入口脚本可能带着 Windows 的 CRLF 进镜像，sh 会报 "\r: not found"，这里就地剥掉。
RUN sed -i 's/\r$//' docker-entrypoint.sh && chmod +x docker-entrypoint.sh

# 运行期要写的目录先建好并交给 appuser。这一步必须在切 USER **之前**：
# 切完就没有 chown 的权限了。空目录也要建 —— bind mount 挂上来时 docker 会用
# 宿主目录覆盖这里的内容，但没挂 mount 的部署（docker run 裸跑）就靠这几行。
#
# /ms-playwright 刻意不 chown：浏览器内核是 root 装的 755，appuser 只读即可执行；
# 给它写权限反而让逃逸出来的脚本能改浏览器二进制。
RUN set -eux; \
    mkdir -p uploads reports_output/allure reports_output/html reports_output/perf \
             runtime logs .secrets; \
    chown -R appuser:appuser /app/backend

# 到此为止都需要 root（apt / pip / playwright install / chown）。之后一律降权。
USER appuser

EXPOSE 3088

# /health 是后端自带的裸端点（不在 /api/v1 前缀下），返回 {"status":"ok"}
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:3088/health', timeout=4).status==200 else 1)"

ENTRYPOINT ["./docker-entrypoint.sh"]
