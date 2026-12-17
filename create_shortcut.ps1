$workDir = $PSScriptRoot

$WshShell = New-Object -comObject WScript.Shell
$DesktopPath = [Environment]::GetFolderPath("Desktop")
$Shortcut = $WshShell.CreateShortcut("$DesktopPath\Plainspoken.lnk")

$pythonwPath = Join-Path $workDir ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $pythonwPath)) {
    $pythonwPath = (Get-Command pythonw -ErrorAction SilentlyContinue).Source
    if (-not $pythonwPath) { $pythonwPath = "pythonw.exe" }
}

$Shortcut.TargetPath = $pythonwPath
$Shortcut.Arguments = "run.py"
$Shortcut.WorkingDirectory = $workDir
$Shortcut.IconLocation = Join-Path $workDir "icon.ico"
$Shortcut.WindowStyle = 7
$Shortcut.Save()

Write-Host "Acceso directo 'Plainspoken' creado en el Escritorio."
Write-Host "TargetPath resuelto: $pythonwPath"
Write-Host "WorkingDirectory: $($Shortcut.WorkingDirectory)"
