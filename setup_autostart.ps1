# Plainspoken - Setup Windows Task Scheduler auto-start
# Run: powershell -ExecutionPolicy Bypass -File setup_autostart.ps1
# Idempotent: updates the task if it already exists.

$taskName = "Plainspoken"
$description = "Plainspoken Voice Productivity Suite - starts at login"
$workDir = $PSScriptRoot

$pythonwPath = Join-Path $workDir ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $pythonwPath)) {
    $pythonwPath = (Get-Command pythonw -ErrorAction SilentlyContinue).Source
    if (-not $pythonwPath) { $pythonwPath = "pythonw.exe" }
}

# Remove existing task if present
$existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($existing) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    Write-Host "[OK] Removed existing task '$taskName'"
}

# Action: run pythonw directly (avoids a visible cmd.exe console)
$action = New-ScheduledTaskAction `
    -Execute $pythonwPath `
    -Argument "run.py" `
    -WorkingDirectory $workDir

# Trigger: at user logon
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME

# Settings: restart on failure, don't stop if on battery, run indefinitely
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit (New-TimeSpan -Days 0) `
    -StartWhenAvailable

# Register
Register-ScheduledTask `
    -TaskName $taskName `
    -Description $description `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -RunLevel Limited

Write-Host ""
Write-Host "[OK] Task '$taskName' registered successfully."
Write-Host "     Trigger: At logon of $env:USERNAME"
Write-Host "     Action:  $pythonwPath run.py"
Write-Host "     Restart: 3 attempts, 1 min interval on failure"
Write-Host ""
Write-Host "Verify with: schtasks /query /tn `"Plainspoken`""
