@echo off
setlocal

set "PROJECT_SCRIPT=%~dp0scripts\project.ps1"

if not exist "%PROJECT_SCRIPT%" (
    echo [Prism] Missing helper script: %PROJECT_SCRIPT%
    exit /b 1
)

powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%PROJECT_SCRIPT%" -Action start %*
set "EXIT_CODE=%ERRORLEVEL%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo [Prism] Start failed. Check the message above and logs\*.error.log.
)

exit /b %EXIT_CODE%
