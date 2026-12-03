[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$workspaceRoot = $PSScriptRoot
$pythonPath = Join-Path $workspaceRoot "venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw "Python virtual environment not found: $pythonPath"
}

Write-Host "Running backend tests (unit)..."
Push-Location (Join-Path $workspaceRoot "backend")
try {
    # 后端测试拆两个独立 pytest 会话：真机级测试（marker: real_machine——起子进程/
    # 真 SSH/OCR/录像）与普通单测混在同一条命令里约 65% 处随机互相干扰挂死
    # （Windows 管道/句柄残留，取证见 docs/性能测试_任务清单.md §11）。
    # 各自独立会话稳定全过。
    & $pythonPath -m pytest -m "not real_machine"
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
    Write-Host "Running backend tests (real-machine)..."
    & $pythonPath -m pytest -m "real_machine"
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
}
finally {
    Pop-Location
}

Write-Host "Running frontend tests..."
Push-Location (Join-Path $workspaceRoot "frontend")
try {
    & npm test
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
}
finally {
    Pop-Location
}

Write-Host "All unit tests passed."
