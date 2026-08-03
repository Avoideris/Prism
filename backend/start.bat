@echo off
REM 后端启动脚本 —— 端口固定 3088（需求锁定），由 app/config.py 的 PORT 提供。
REM 用法：在 backend 目录下双击或执行 start.bat
setlocal
cd /d "%~dp0"

set PY=..\venv\Scripts\python.exe
if not exist "%PY%" (
    echo [错误] 未找到虚拟环境 %PY%
    echo 请先在项目根目录创建 venv 并安装 backend\requirements.txt
    exit /b 1
)

echo 启动 ATP 后端 http://127.0.0.1:3088  ^(文档 /docs^)
"%PY%" -m app.main
endlocal
