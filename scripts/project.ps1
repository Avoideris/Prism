[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("start", "stop")]
    [string]$Action,

    [switch]$NoBrowser,

    # Production mode. Differences from dev:
    #   frontend - next build output served by next start; every route is
    #              prebuilt, so switching menus no longer waits for on-demand
    #              compilation (dev pays 1-3s the first time each route opens).
    #   backend  - uvicorn without --reload, and DEBUG=false.
    # The frontend bundle goes to frontend\.next-prod (via NEXT_DIST_DIR, see
    # next.config.js) so it never overwrites the dev .next cache; switching
    # modes back and forth does not invalidate the other one's cache.
    [switch]$Prod,

    # Force a frontend rebuild (only meaningful with -Prod).
    # Without it the build is rebuilt automatically when any source file is
    # newer than the last build.
    [switch]$Rebuild
)

$ErrorActionPreference = "Stop"

$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path.TrimEnd("\")
$BackendDirectory = Join-Path $ProjectRoot "backend"
$FrontendDirectory = Join-Path $ProjectRoot "frontend"
$RuntimeDirectory = Join-Path $ProjectRoot ".run"
$LogDirectory = Join-Path $ProjectRoot "logs"
$BackendPort = 3088
$FrontendPort = 3066

# Production build output directory, relative to frontend\. Dev keeps the
# default .next, so both builds can live side by side.
$FrontendProdDistDir = ".next-prod"
$Mode = if ($Prod) { "prod" } else { "dev" }

function Write-Status {
    param([string]$Message)
    Write-Host "[Prism] $Message"
}

function Get-ListenerProcessId {
    param([int]$Port)

    $connection = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($null -eq $connection) {
        return $null
    }
    return [int]$connection.OwningProcess
}

function Get-ProcessChain {
    param([int]$ProcessId)

    $result = @()
    $visited = @{}
    $currentId = $ProcessId

    while ($currentId -gt 0 -and -not $visited.ContainsKey($currentId)) {
        $visited[$currentId] = $true
        $process = Get-CimInstance Win32_Process -Filter "ProcessId=$currentId" -ErrorAction SilentlyContinue
        if ($null -eq $process) {
            break
        }
        $result += $process
        $currentId = [int]$process.ParentProcessId
    }

    return $result
}

function Test-ProjectServiceProcess {
    param(
        $Process,
        [ValidateSet("backend", "frontend")]
        [string]$Service
    )

    $commandLine = [string]$Process.CommandLine
    $executablePath = [string]$Process.ExecutablePath
    $projectMarker = $ProjectRoot.ToLowerInvariant()
    $commandLower = $commandLine.ToLowerInvariant()
    $executableLower = $executablePath.ToLowerInvariant()
    $belongsToProject = $commandLower.Contains($projectMarker) -or $executableLower.Contains($projectMarker)

    if ($Service -eq "backend") {
        return $belongsToProject -and
            $commandLower.Contains("uvicorn") -and
            $commandLower.Contains("app.main:app") -and
            $commandLower.Contains([string]$BackendPort)
    }

    $frontendMarker = $FrontendDirectory.ToLowerInvariant()
    return $commandLower.Contains($frontendMarker) -and
        ($commandLower.Contains("next") -or $commandLower.Contains("npm"))
}

function Find-ProjectServiceOwner {
    param(
        [int]$ListenerProcessId,
        [ValidateSet("backend", "frontend")]
        [string]$Service
    )

    $matches = @(Get-ProcessChain -ProcessId $ListenerProcessId |
        Where-Object { Test-ProjectServiceProcess -Process $_ -Service $Service })
    if ($matches.Count -eq 0) {
        return $null
    }

    # The final match is the highest confirmed project process in the tree.
    return [int]$matches[-1].ProcessId
}

function Get-ServiceRunningMode {
    <#
      Decide whether the service listening on a port runs in dev or prod mode.
      This reads the process chain command lines instead of the state file, so
      processes left over from an earlier session are still classified right.
        backend  - "--reload" on the command line means dev.
        frontend - in dev the listener is start-server.js whose parent is
                   "next dev"; in prod the listener itself is "next start".
                   One of the two always shows up somewhere in the chain.
    #>
    param(
        [int]$ListenerProcessId,
        [ValidateSet("backend", "frontend")]
        [string]$Service
    )

    $lines = @(Get-ProcessChain -ProcessId $ListenerProcessId |
        ForEach-Object { ([string]$_.CommandLine).ToLowerInvariant() })
    if ($lines.Count -eq 0) {
        return $null
    }

    if ($Service -eq "backend") {
        if ($lines -match "--reload") {
            return "dev"
        }
        return "prod"
    }

    if (($lines -match "next dev") -or ($lines -match "run dev")) {
        return "dev"
    }
    if (($lines -match "next start") -or ($lines -match "run start")) {
        return "prod"
    }
    return $null
}

function Get-StatePath {
    param([string]$Service)
    return Join-Path $RuntimeDirectory "$Service.json"
}

function Save-ServiceState {
    param(
        [string]$Service,
        [int]$ProcessId,
        [int]$Port,
        [bool]$Adopted,
        [string]$ServiceMode = "dev"
    )

    $process = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    $startTimeUtc = $null
    if ($null -ne $process) {
        $startTimeUtc = $process.StartTime.ToUniversalTime().ToString("o")
    }

    $state = [ordered]@{
        service = $Service
        processId = $ProcessId
        port = $Port
        startTimeUtc = $startTimeUtc
        adopted = $Adopted
        mode = $ServiceMode
    }
    $state | ConvertTo-Json | Set-Content -Path (Get-StatePath -Service $Service) -Encoding ASCII
}

function Wait-HttpReady {
    param(
        [string]$Url,
        [int]$TimeoutSeconds,
        [int]$ProcessId = 0
    )

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if ($ProcessId -gt 0 -and $null -eq (Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)) {
            return $false
        }
        try {
            $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 3
            if ($response.StatusCode -ge 200 -and $response.StatusCode -lt 500) {
                return $true
            }
        }
        catch {
            Start-Sleep -Milliseconds 500
        }
    }
    return $false
}

function Stop-ProcessTree {
    param([int]$ProcessId)

    if ($null -eq (Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)) {
        return $true
    }

    & taskkill.exe /PID $ProcessId /T /F *> $null
    return $LASTEXITCODE -eq 0
}

function Confirm-StateProcess {
    param($State)

    $process = Get-Process -Id ([int]$State.processId) -ErrorAction SilentlyContinue
    if ($null -eq $process -or [string]::IsNullOrWhiteSpace([string]$State.startTimeUtc)) {
        return $false
    }

    $actualStart = $process.StartTime.ToUniversalTime()
    $expectedStart = [DateTime]::Parse([string]$State.startTimeUtc).ToUniversalTime()
    return [Math]::Abs(($actualStart - $expectedStart).TotalSeconds) -lt 1
}

function Start-PrismService {
    param(
        [ValidateSet("backend", "frontend")]
        [string]$Service,
        [int]$Port,
        [string]$Executable,
        [string[]]$Arguments,
        [string]$WorkingDirectory,
        [string]$ReadyUrl,
        [int]$ReadyTimeout,
        # Skip adoption even when the running process is already in the
        # requested mode. Always set in prod mode, because neither prod process
        # picks up source changes on its own: uvicorn runs without --reload, and
        # "next start" loads the build manifest and BUILD_ID once at boot (after
        # a rebuild its chunk URLs no longer exist on disk, since the build
        # overwrote them). Adopting a prod process therefore just serves stale
        # code. Dev keeps adopting on purpose: it hot-reloads anyway, and
        # restarting would throw away the in-memory webpack cache that makes
        # already-visited routes fast.
        [switch]$ForceRestart
    )

    $listenerProcessId = Get-ListenerProcessId -Port $Port
    if ($null -ne $listenerProcessId) {
        $ownerProcessId = Find-ProjectServiceOwner -ListenerProcessId $listenerProcessId -Service $Service
        if ($null -eq $ownerProcessId) {
            throw "Port $Port is already used by an unrelated process (PID $listenerProcessId)."
        }

        # Only adopt a process running in the same mode. A different mode has
        # to be stopped first, otherwise we would report "prod is ready" while
        # the dev server is still the one serving the port.
        $runningMode = Get-ServiceRunningMode -ListenerProcessId $listenerProcessId -Service $Service
        if ($runningMode -eq $Mode -and -not $ForceRestart) {
            Save-ServiceState -Service $Service -ProcessId $ownerProcessId -Port $Port -Adopted $true -ServiceMode $Mode
            Write-Status "$Service is already running in $Mode mode on port $Port (PID $ownerProcessId)."
            return
        }

        if ($ForceRestart -and $runningMode -eq $Mode) {
            Write-Status "$Service is already in $Mode mode but must restart to pick up changes; stopping PID $ownerProcessId ..."
        }
        else {
            $shownMode = if ($null -eq $runningMode) { "unknown" } else { $runningMode }
            Write-Status "$Service is running in $shownMode mode; stopping it to switch to $Mode mode ..."
        }
        Stop-ProcessTree -ProcessId $ownerProcessId | Out-Null
        Start-Sleep -Milliseconds 800
        if ($null -ne (Get-ListenerProcessId -Port $Port)) {
            throw "Could not free port $Port before starting $Service in $Mode mode. Run stop.bat first."
        }
        Remove-Item (Get-StatePath -Service $Service) -Force -ErrorAction SilentlyContinue
    }

    $stdoutLog = Join-Path $LogDirectory "$Service.log"
    $stderrLog = Join-Path $LogDirectory "$Service.error.log"
    Write-Status "Starting $Service on port $Port ($Mode mode) ..."
    $process = Start-Process -FilePath $Executable `
        -ArgumentList $Arguments `
        -WorkingDirectory $WorkingDirectory `
        -WindowStyle Hidden `
        -RedirectStandardOutput $stdoutLog `
        -RedirectStandardError $stderrLog `
        -PassThru

    Save-ServiceState -Service $Service -ProcessId $process.Id -Port $Port -Adopted $false -ServiceMode $Mode

    if (-not (Wait-HttpReady -Url $ReadyUrl -TimeoutSeconds $ReadyTimeout -ProcessId $process.Id)) {
        Stop-ProcessTree -ProcessId $process.Id | Out-Null
        Remove-Item (Get-StatePath -Service $Service) -Force -ErrorAction SilentlyContinue
        throw "$Service did not become ready. Check $stdoutLog and $stderrLog."
    }

    Write-Status "$Service is ready (PID $($process.Id))."
}

function Test-FrontendBuildStale {
    <#
      Is the production bundle out of date? It is stale when BUILD_ID is missing,
      or when any file under src\ / public\ or any build-related config file is
      newer than BUILD_ID. That way editing frontend code and running
      start.bat -Prod rebuilds automatically instead of serving a stale UI.
    #>
    $buildIdPath = Join-Path $FrontendDirectory "$FrontendProdDistDir\BUILD_ID"
    if (-not (Test-Path $buildIdPath -PathType Leaf)) {
        return $true
    }

    $builtAtUtc = (Get-Item $buildIdPath).LastWriteTimeUtc
    $newestUtc = $null

    foreach ($dirName in @("src", "public")) {
        $dir = Join-Path $FrontendDirectory $dirName
        if (-not (Test-Path $dir -PathType Container)) {
            continue
        }
        $candidate = Get-ChildItem -Path $dir -Recurse -File -ErrorAction SilentlyContinue |
            Sort-Object LastWriteTimeUtc -Descending |
            Select-Object -First 1
        if ($null -ne $candidate -and ($null -eq $newestUtc -or $candidate.LastWriteTimeUtc -gt $newestUtc)) {
            $newestUtc = $candidate.LastWriteTimeUtc
        }
    }

    $configFiles = @(
        "package.json",
        "next.config.js",
        "tailwind.config.ts",
        "postcss.config.js",
        "tsconfig.json",
        ".env.local"
    )
    foreach ($fileName in $configFiles) {
        $file = Join-Path $FrontendDirectory $fileName
        if (-not (Test-Path $file -PathType Leaf)) {
            continue
        }
        $ts = (Get-Item $file).LastWriteTimeUtc
        if ($null -eq $newestUtc -or $ts -gt $newestUtc) {
            $newestUtc = $ts
        }
    }

    if ($null -eq $newestUtc) {
        return $false
    }
    return $newestUtc -gt $builtAtUtc
}

function Invoke-FrontendBuild {
    param([string]$NpmPath)

    if ($Rebuild) {
        Write-Status "Rebuilding frontend production bundle (forced) ..."
    }
    elseif (Test-FrontendBuildStale) {
        Write-Status "Frontend sources are newer than the last build; rebuilding ..."
    }
    else {
        Write-Status "Frontend production build is up to date ($FrontendProdDistDir)."
        return
    }

    Write-Status "This takes a few minutes; output goes to frontend\$FrontendProdDistDir"
    $previousDistDir = $env:NEXT_DIST_DIR
    $env:NEXT_DIST_DIR = $FrontendProdDistDir
    Push-Location $FrontendDirectory
    try {
        & $NpmPath run build
        if ($LASTEXITCODE -ne 0) {
            throw "Frontend build failed with exit code $LASTEXITCODE."
        }
    }
    finally {
        Pop-Location
        $env:NEXT_DIST_DIR = $previousDistDir
    }
    Write-Status "Frontend build finished."
}

function Start-Prism {
    New-Item -ItemType Directory -Force -Path $RuntimeDirectory, $LogDirectory | Out-Null

    $python = Join-Path $ProjectRoot "venv\Scripts\python.exe"
    if (-not (Test-Path $python -PathType Leaf)) {
        throw "Python virtual environment not found: $python"
    }
    if (-not (Test-Path (Join-Path $BackendDirectory ".env") -PathType Leaf)) {
        throw "Backend configuration not found: backend\.env"
    }

    $npmCommand = Get-Command npm.cmd -ErrorAction SilentlyContinue
    if ($null -eq $npmCommand) {
        throw "npm.cmd was not found. Install Node.js and add it to PATH."
    }
    if (-not (Test-Path (Join-Path $FrontendDirectory "node_modules") -PathType Container)) {
        Write-Status "Installing frontend dependencies ..."
        & $npmCommand.Source install --prefix $FrontendDirectory
        if ($LASTEXITCODE -ne 0) {
            throw "npm install failed with exit code $LASTEXITCODE."
        }
    }

    if ($Prod) {
        Invoke-FrontendBuild -NpmPath $npmCommand.Source
    }
    elseif ($Rebuild) {
        Write-Warning "-Rebuild only applies to -Prod; ignoring it in dev mode."
    }

    # Backend: dev keeps --reload and the DEBUG value from .env; prod drops
    # --reload and forces DEBUG=false through an environment variable --
    # pydantic-settings ranks environment variables above .env, so there is no
    # need to edit backend\.env.
    # Keep a single worker in both modes: exec_stream's event bus (_buses) is an
    # in-process dict and Redis is only an optional backplane, so multiple
    # workers would break SSE execution logs whenever Redis is not running.
    $backendArguments = @("-m", "uvicorn", "app.main:app")
    if (-not $Prod) {
        $backendArguments += "--reload"
    }
    $backendArguments += @("--host", "0.0.0.0", "--port", [string]$BackendPort)

    if ($Prod) {
        $env:DEBUG = "false"
    }
    else {
        Remove-Item Env:\DEBUG -ErrorAction SilentlyContinue
    }

    Start-PrismService `
        -Service "backend" `
        -Port $BackendPort `
        -Executable $python `
        -Arguments $backendArguments `
        -WorkingDirectory $BackendDirectory `
        -ReadyUrl "http://127.0.0.1:$BackendPort/health" `
        -ReadyTimeout 45 `
        -ForceRestart:$Prod

    # Frontend: dev runs "next dev" against .next; prod runs "next start"
    # against .next-prod.
    if ($Prod) {
        $env:NEXT_DIST_DIR = $FrontendProdDistDir
        $frontendArguments = @("run", "start")
        $frontendReadyTimeout = 60
    }
    else {
        Remove-Item Env:\NEXT_DIST_DIR -ErrorAction SilentlyContinue
        $frontendArguments = @("run", "dev")
        $frontendReadyTimeout = 120
    }

    Start-PrismService `
        -Service "frontend" `
        -Port $FrontendPort `
        -Executable $npmCommand.Source `
        -Arguments $frontendArguments `
        -WorkingDirectory $FrontendDirectory `
        -ReadyUrl "http://127.0.0.1:$FrontendPort" `
        -ReadyTimeout $frontendReadyTimeout `
        -ForceRestart:$Prod

    Write-Host ""
    if ($Prod) {
        Write-Status "Mode: PRODUCTION (routes prebuilt, no on-demand compile)"
    }
    else {
        Write-Status "Mode: development (hot reload; first click on each menu compiles on demand)"
    }
    Write-Status "Frontend: http://localhost:$FrontendPort"
    if ($Prod) {
        Write-Status "Backend API: http://localhost:$BackendPort/api/v1"
        Write-Status "Backend docs: disabled (DEBUG=false in production mode)"
        Write-Status "Changed frontend code? Run: start.bat -Prod   (rebuilds automatically)"
        Write-Status "Back to development: stop.bat then start.bat"
    }
    else {
        Write-Status "Backend docs: http://localhost:$BackendPort/docs"
        Write-Status "Want production speed? Run: stop.bat then start.bat -Prod"
    }
    Write-Status "Logs: $LogDirectory"
    Write-Status "Use stop.bat to stop both services."

    if (-not $NoBrowser) {
        Start-Process "http://localhost:$FrontendPort"
    }
}

function Stop-PrismService {
    param(
        [ValidateSet("backend", "frontend")]
        [string]$Service,
        [int]$Port
    )

    $stopped = $false
    $statePath = Get-StatePath -Service $Service
    if (Test-Path $statePath -PathType Leaf) {
        try {
            $state = Get-Content -Raw $statePath | ConvertFrom-Json
            if (Confirm-StateProcess -State $state) {
                Write-Status "Stopping $Service process tree (PID $($state.processId)) ..."
                $stopped = Stop-ProcessTree -ProcessId ([int]$state.processId)
                Start-Sleep -Milliseconds 500
            }
        }
        catch {
            Write-Warning "Could not use ${Service} state file: $($_.Exception.Message)"
        }
    }

    $listenerProcessId = Get-ListenerProcessId -Port $Port
    if ($null -ne $listenerProcessId) {
        $ownerProcessId = Find-ProjectServiceOwner -ListenerProcessId $listenerProcessId -Service $Service
        if ($null -eq $ownerProcessId) {
            Write-Warning "Port $Port is owned by an unrelated process (PID $listenerProcessId); it was not stopped."
            return $false
        }

        Write-Status "Stopping remaining $Service process tree (PID $ownerProcessId) ..."
        $stopped = (Stop-ProcessTree -ProcessId $ownerProcessId) -or $stopped
        Start-Sleep -Milliseconds 500
    }

    $remainingProcessId = Get-ListenerProcessId -Port $Port
    if ($null -eq $remainingProcessId) {
        Remove-Item $statePath -Force -ErrorAction SilentlyContinue
        if ($stopped) {
            Write-Status "$Service stopped."
        }
        else {
            Write-Status "$Service was not running."
        }
        return $true
    }

    Write-Warning "$Service is still listening on port $Port (PID $remainingProcessId)."
    return $false
}

function Stop-Prism {
    New-Item -ItemType Directory -Force -Path $RuntimeDirectory | Out-Null
    $frontendStopped = Stop-PrismService -Service "frontend" -Port $FrontendPort
    $backendStopped = Stop-PrismService -Service "backend" -Port $BackendPort

    if (-not $frontendStopped -or -not $backendStopped) {
        throw "One or more services could not be stopped."
    }

    Write-Host ""
    Write-Status "All Prism services are stopped."
}

try {
    if ($Action -eq "start") {
        Start-Prism
    }
    else {
        Stop-Prism
    }
    exit 0
}
catch {
    Write-Error $_.Exception.Message
    exit 1
}
