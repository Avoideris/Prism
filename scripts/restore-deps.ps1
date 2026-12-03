# Prism 本地依赖一键还原（删 venv / node_modules 后用）。
#
# 为什么仓库里没有 venv 和 frontend\node_modules：
#   它们是可再生依赖（约 1.3G），不进 git、不占仓库体积。
#   需要本地直接跑（非 Docker）时执行本脚本，依据 requirements.txt /
#   package-lock.json 原样还原，结果与删除前完全一致。
#
# 更省事的方式是不还原、直接用 Docker：
#   docker compose up -d --build
#
# 用法（PowerShell）：
#   powershell -ExecutionPolicy Bypass -File scripts\restore-deps.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\restore-deps.ps1 backend
#   powershell -ExecutionPolicy Bypass -File scripts\restore-deps.ps1 frontend
param(
    [ValidateSet('all','backend','frontend')]
    [string]$What = 'all'
)
$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Restore-Backend {
    Write-Host "[backend] 创建 venv 并安装依赖…"
    if (-not (Test-Path "$Root\venv")) {
        python -m venv "$Root\venv"
    }
    $venvPy = Join-Path $Root 'venv\Scripts\python.exe'
    & $venvPy -m pip install --upgrade pip
    & $venvPy -m pip install -r "$Root\backend\requirements.txt"
    Write-Host "[backend] 完成。"
}

function Restore-Frontend {
    Write-Host "[frontend] npm ci（按 package-lock.json 精确还原）…"
    Push-Location "$Root\frontend"
    try {
        if (Test-Path 'package-lock.json') { npm ci } else { npm install }
    } finally {
        Pop-Location
    }
    Write-Host "[frontend] 完成。"
}

switch ($What) {
    'backend'  { Restore-Backend }
    'frontend' { Restore-Frontend }
    'all'      { Restore-Backend; Restore-Frontend }
}

Write-Host ""
Write-Host "依赖已还原。后端启动见 start.bat，前端：cd frontend; npm run dev"
