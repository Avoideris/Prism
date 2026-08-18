[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$workspaceRoot = $PSScriptRoot
$pythonPath = Join-Path $workspaceRoot "venv\Scripts\python.exe"

if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw "Python virtual environment not found: $pythonPath"
}

Write-Host "Running backend tests..."
Push-Location (Join-Path $workspaceRoot "backend")
try {
    & $pythonPath -m pytest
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
