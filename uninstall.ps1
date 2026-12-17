<#
.SYNOPSIS
    Removes Plainspoken installed by install.ps1.

.DESCRIPTION
    powershell -ExecutionPolicy Bypass -File "%LOCALAPPDATA%\Plainspoken\uninstall.ps1" [-Purge]

    By default your data is kept (settings.json with your API keys, db\ with dictations and
    meetings, recordings\, logs\) so a reinstall picks it up again. -Purge deletes everything.
#>
[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA "Plainspoken"),
    [switch]$Purge
)

$ErrorActionPreference = "Stop"
$InstallDir = [IO.Path]::GetFullPath($InstallDir)
if (-not (Test-Path (Join-Path $InstallDir "run.py"))) {
    Write-Host "No Plainspoken install found in $InstallDir"
    return
}

# 1. Stop running instances from this folder
$venvDir = Join-Path $InstallDir ".venv"
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($venvDir, [StringComparison]::OrdinalIgnoreCase) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 1

# 2. Shortcuts that point into this folder
foreach ($dir in @([Environment]::GetFolderPath("Programs"), [Environment]::GetFolderPath("Startup"),
                   [Environment]::GetFolderPath("Desktop"))) {
    $lnk = Join-Path $dir "Plainspoken.lnk"
    if (Test-Path $lnk) {
        $target = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk).TargetPath
        if ($target -and $target.StartsWith($InstallDir, [StringComparison]::OrdinalIgnoreCase)) {
            Remove-Item $lnk -Force
            Write-Host "Removed $lnk"
        }
    }
}

# 3. Scheduled task from setup_autostart.ps1, only if it runs this install
$task = Get-ScheduledTask -TaskName "Plainspoken" -ErrorAction SilentlyContinue
if ($task -and ($task.Actions | Where-Object { $_.Execute -and $_.Execute.StartsWith($InstallDir, [StringComparison]::OrdinalIgnoreCase) })) {
    Unregister-ScheduledTask -TaskName "Plainspoken" -Confirm:$false
    Write-Host "Removed scheduled task 'Plainspoken'"
}

# 4. Files
if ($Purge) {
    Set-Location $env:TEMP
    Remove-Item -Recurse -Force $InstallDir
    Write-Host "Removed $InstallDir (including your data)."
} else {
    $keep = @("settings.json", "db", "recordings", "logs")
    Get-ChildItem -Path $InstallDir -Force | Where-Object { $keep -notcontains $_.Name } |
        ForEach-Object { Remove-Item -Recurse -Force -LiteralPath $_.FullName }
    # db\ also holds code (models.py); keep only the data files in it.
    $db = Join-Path $InstallDir "db"
    if (Test-Path $db) {
        Get-ChildItem -Path $db -Force | Where-Object { $_.Name -notlike "*.db*" -and $_.Name -ne "backups" } |
            ForEach-Object { Remove-Item -Recurse -Force -LiteralPath $_.FullName }
    }
    Write-Host "Plainspoken removed. Your data was kept in $InstallDir (run with -Purge to delete it)."
}
