@echo off
setlocal
rem Let Windows PowerShell discover its own modules when launched from PowerShell 7.
set "PSModulePath="
title Plainspoken
echo Installing Plainspoken for this Windows user...
echo Keep this window open while Python and audio packages download.
if not exist "%~dp0run.py" (
    echo Extract the entire ZIP before starting the installer.
    if not defined CI pause
    exit /b 1
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
if errorlevel 1 (
    echo Installation stopped. Review the message above before retrying.
    if not defined CI pause
    exit /b 1
)
echo Installed. On first use, allow microphone access and wait for the model.
if not defined CI timeout /t 5 >nul
exit /b 0
