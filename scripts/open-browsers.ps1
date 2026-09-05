<#
.SYNOPSIS
    分别用 Edge 和 Chrome 打开同一个地址（默认 https://vsllm.com/console/personal）。

.DESCRIPTION
    两个浏览器各开一个新窗口，互不干扰。可执行文件是**探测**出来的，不写死目录：
    这台机器上 Edge 装在 D:\Program Files (x86)、Chrome 在 C:\Program Files，
    写死 %ProgramFiles% 会直接找不到。探测顺序是注册表 App Paths → 各常见安装目录。

.PARAMETER Edge
    只开 Edge。与 -Chrome 都不给时两个都开。

.PARAMETER Chrome
    只开 Chrome。

.PARAMETER Url
    要打开的地址。

.PARAMETER Private
    用无痕窗口（Edge 是 -inprivate，Chrome 是 --incognito）。

.PARAMETER FreshProfile
    每个浏览器用一份独立的临时用户目录，登录态与你日常的浏览器完全隔离，
    两边也互不共享 cookie——同一站点要同时登两个账号时用这个。
    目录建在 %TEMP%\browser-launch\，用完可以直接删。

.EXAMPLE
    powershell -NoProfile -File scripts\open-browsers.ps1
    两个浏览器都打开 https://vsllm.com/console/personal

.EXAMPLE
    powershell -NoProfile -File scripts\open-browsers.ps1 -Chrome -Private
    只用 Chrome 无痕窗口打开

.EXAMPLE
    powershell -NoProfile -File scripts\open-browsers.ps1 -FreshProfile -Url https://example.com
    两个浏览器各用独立临时身份打开指定地址
#>
[CmdletBinding()]
param(
    [switch]$Edge,
    [switch]$Chrome,
    [string]$Url = "https://vsllm.com/console/personal",
    [switch]$Private,
    [switch]$FreshProfile
)

$ErrorActionPreference = "Stop"

function Find-Browser {
    <#
        按可靠性从高到低找可执行文件：
        1. 注册表 App Paths —— 安装器自己登记的位置，能覆盖装到任意盘的情况；
        2. 常见目录 —— App Paths 缺失或为空时兜底（本机实测两个键都读不到值）。
        找不到返回 $null，由调用方决定是报错还是跳过。
    #>
    param(
        [Parameter(Mandatory)][string]$ExeName,
        [Parameter(Mandatory)][string[]]$Candidates
    )

    foreach ($root in @("HKLM:\SOFTWARE", "HKCU:\SOFTWARE")) {
        $key = Join-Path $root "Microsoft\Windows\CurrentVersion\App Paths\$ExeName"
        $item = Get-Item $key -ErrorAction SilentlyContinue
        if ($item) {
            # 默认值是未命名值，Get-ItemProperty 取 '(default)' 在某些机器上是空的，
            # 用 GetValue('') 直接读更稳。
            $path = $item.GetValue("")
            if ($path) {
                $path = $path.Trim('"')
                if (Test-Path $path -PathType Leaf) { return $path }
            }
        }
    }

    foreach ($path in $Candidates) {
        if ($path -and (Test-Path $path -PathType Leaf)) { return $path }
    }

    return $null
}

function Start-Browser {
    param(
        [Parameter(Mandatory)][string]$Label,
        [Parameter(Mandatory)][string]$ExePath,
        [Parameter(Mandatory)][string]$TargetUrl,
        [Parameter(Mandatory)][AllowEmptyCollection()][string[]]$ExtraArguments
    )

    # --new-window / -inprivate 之类的开关必须排在 URL 前面，URL 放最后一个位置参数。
    $arguments = @($ExtraArguments) + @($TargetUrl)
    Start-Process -FilePath $ExePath -ArgumentList $arguments | Out-Null
    Write-Host ("[{0}] {1}" -f $Label, $TargetUrl) -ForegroundColor Green
    Write-Host ("        {0} {1}" -f $ExePath, ($arguments -join " ")) -ForegroundColor DarkGray
}

# 两个开关都不给时默认全开——最常用的就是"两边对比着看"。
$wantEdge = $Edge -or (-not $Edge -and -not $Chrome)
$wantChrome = $Chrome -or (-not $Edge -and -not $Chrome)

$programFiles = ${env:ProgramFiles}
$programFilesX86 = ${env:ProgramFiles(x86)}
$localAppData = ${env:LOCALAPPDATA}

$profileRoot = Join-Path $env:TEMP "browser-launch"
$launched = 0

if ($wantEdge) {
    $exe = Find-Browser -ExeName "msedge.exe" -Candidates @(
        (Join-Path $programFilesX86 "Microsoft\Edge\Application\msedge.exe"),
        (Join-Path $programFiles "Microsoft\Edge\Application\msedge.exe"),
        (Join-Path $localAppData "Microsoft\Edge\Application\msedge.exe")
    )
    if (-not $exe) {
        Write-Warning "没找到 Edge（msedge.exe）；跳过。"
    }
    else {
        # 不能叫 $args：那是 PowerShell 的自动变量（未绑定参数数组）。
        $browserArgs = @("--new-window")
        if ($Private) { $browserArgs += "-inprivate" }
        if ($FreshProfile) {
            $dir = Join-Path $profileRoot "edge"
            New-Item -ItemType Directory -Path $dir -Force | Out-Null
            $browserArgs += @("--user-data-dir=$dir", "--no-first-run", "--no-default-browser-check")
        }
        Start-Browser -Label "Edge  " -ExePath $exe -TargetUrl $Url -ExtraArguments $browserArgs
        $launched++
    }
}

if ($wantChrome) {
    $exe = Find-Browser -ExeName "chrome.exe" -Candidates @(
        (Join-Path $programFiles "Google\Chrome\Application\chrome.exe"),
        (Join-Path $programFilesX86 "Google\Chrome\Application\chrome.exe"),
        (Join-Path $localAppData "Google\Chrome\Application\chrome.exe")
    )
    if (-not $exe) {
        Write-Warning "没找到 Chrome（chrome.exe）；跳过。"
    }
    else {
        $browserArgs = @("--new-window")
        if ($Private) { $browserArgs += "--incognito" }
        if ($FreshProfile) {
            $dir = Join-Path $profileRoot "chrome"
            New-Item -ItemType Directory -Path $dir -Force | Out-Null
            $browserArgs += @("--user-data-dir=$dir", "--no-first-run", "--no-default-browser-check")
        }
        Start-Browser -Label "Chrome" -ExePath $exe -TargetUrl $Url -ExtraArguments $browserArgs
        $launched++
    }
}

if ($launched -eq 0) {
    throw "一个浏览器都没启动：Edge 与 Chrome 都没找到。"
}

if ($FreshProfile) {
    Write-Host ("独立用户目录：{0}（不用了可以整个删掉）" -f $profileRoot) -ForegroundColor DarkGray
}
