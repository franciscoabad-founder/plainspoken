<#
.SYNOPSIS
    One-command installer for Plainspoken (Windows 10/11, no admin rights).

.DESCRIPTION
    Usage (PowerShell):
        irm https://raw.githubusercontent.com/franciscoabad-founder/plainspoken/main/install.ps1 | iex

    Or, from a downloaded copy / release zip:
        powershell -ExecutionPolicy Bypass -File install.ps1 [-WithLocalWhisper] [-NoAutostart]

    What it does (all per-user, safe to re-run to update):
      1. Checks Windows 10/11 x64.
      2. Gets uv (Astral) from the official installer into <InstallDir>\tools if it is not on PATH.
      3. Uses an existing Python 3.12 or lets uv download one into <InstallDir>\python.
      4. Copies the app into <InstallDir> (default %LOCALAPPDATA%\Plainspoken), keeping your
         settings.json, database and recordings.
      5. Creates <InstallDir>\.venv and installs requirements.txt from PyPI.
      6. Creates settings.json from settings.example.json if missing.
      7. Creates a Start Menu shortcut and (unless -NoAutostart) a Startup shortcut.
      8. Starts Plainspoken hidden and tells you where to add your API key.

    Sources used: astral.sh (uv installer), PyPI (packages), python-build-standalone via uv
    (only if no Python 3.12 is installed), and this repository on GitHub (app code).
#>
[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA "Plainspoken"),
    # Local folder with the app source (a git clone or an extracted release zip).
    # Default: the folder this script lives in, if it contains run.py; else download from GitHub.
    [string]$SourceDir = "",
    [string]$Repo = "franciscoabad-founder/plainspoken",
    # Release tag to download ("latest" = newest GitHub Release, "main" = current main branch).
    [string]$Version = "latest",
    # Also install NVIDIA CUDA libraries so local Whisper can use an NVIDIA GPU (~1 GB extra).
    [switch]$WithLocalWhisper,
    [switch]$NoAutostart,
    [switch]$NoShortcuts,
    [switch]$NoStart
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # Invoke-WebRequest is 10x slower with the progress bar
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

function Write-Step($msg) { Write-Host "==> $msg" -ForegroundColor Cyan }
function Write-Ok($msg)   { Write-Host "    $msg" -ForegroundColor Green }
function Fail($msg)       { Write-Host "ERROR: $msg" -ForegroundColor Red; throw $msg }

function Invoke-Native {
    param([string]$Exe, [string[]]$Arguments)
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { Fail "'$Exe $($Arguments -join ' ')' failed with exit code $LASTEXITCODE" }
}

$started = Get-Date

# ---------------------------------------------------------------------------
# 1. Windows check
# ---------------------------------------------------------------------------
Write-Step "Checking Windows"
if ($env:OS -ne "Windows_NT") { Fail "Plainspoken only runs on Windows 10 or 11." }
$build = [Environment]::OSVersion.Version
if ($build.Major -lt 10) { Fail "Windows 10 or 11 is required (found $build)." }
if (-not [Environment]::Is64BitOperatingSystem) { Fail "A 64-bit Windows is required." }
Write-Ok "Windows $($build.Major).0 build $($build.Build), 64-bit"

$InstallDir = [IO.Path]::GetFullPath($InstallDir)
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
$toolsDir = Join-Path $InstallDir "tools"
$venvDir  = Join-Path $InstallDir ".venv"
$venvPy   = Join-Path $venvDir "Scripts\python.exe"
$venvPyw  = Join-Path $venvDir "Scripts\pythonw.exe"

# Keep uv's downloaded Python and cache inside the install folder so uninstall removes them.
$env:UV_PYTHON_INSTALL_DIR = Join-Path $InstallDir "python"
$env:UV_CACHE_DIR = Join-Path $InstallDir "cache"
$env:UV_NO_MODIFY_PATH = "1"

# ---------------------------------------------------------------------------
# 2. Avoid interrupting recordings during updates
# ---------------------------------------------------------------------------
$running = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.ExecutablePath -and ($_.ExecutablePath -in @((Join-Path $venvDir 'Scripts\python.exe'), (Join-Path $venvDir 'Scripts\pythonw.exe'))) }
if ($running) {
    Fail "Finish any recording and exit Plainspoken from the system tray before updating."
}

# ---------------------------------------------------------------------------
# 3. Get the app source
# ---------------------------------------------------------------------------
Write-Step "Getting Plainspoken"
$tmpRoot = $null
if (-not $SourceDir -and $PSScriptRoot -and (Test-Path (Join-Path $PSScriptRoot "run.py"))) {
    $SourceDir = $PSScriptRoot
}
if (-not $SourceDir) {
    $tmpRoot = Join-Path ([IO.Path]::GetTempPath()) ("plainspoken-install-" + [Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Force -Path $tmpRoot | Out-Null
    $zip = Join-Path $tmpRoot "plainspoken.zip"
    if ($Version -eq "main") {
        $urls = @("https://github.com/$Repo/archive/refs/heads/main.zip")
    } elseif ($Version -eq "latest") {
        $urls = @("https://github.com/$Repo/releases/latest/download/plainspoken.zip",
                  "https://github.com/$Repo/archive/refs/heads/main.zip")
    } else {
        $urls = @("https://github.com/$Repo/releases/download/$Version/plainspoken.zip")
    }
    $got = $false
    foreach ($u in $urls) {
        try {
            Write-Ok "Downloading $u"
            Invoke-WebRequest -Uri $u -OutFile $zip -UseBasicParsing
            $got = $true; break
        } catch { Write-Host "    (not available: $($_.Exception.Message))" }
    }
    if (-not $got) { Fail "Could not download Plainspoken from github.com/$Repo." }
    $extract = Join-Path $tmpRoot "src"
    Expand-Archive -Path $zip -DestinationPath $extract -Force
    $runPy = Get-ChildItem -Path $extract -Filter run.py -Recurse -Depth 2 | Select-Object -First 1
    if (-not $runPy) { Fail "The downloaded archive does not contain run.py." }
    $SourceDir = $runPy.DirectoryName
}
$SourceDir = [IO.Path]::GetFullPath($SourceDir)
if (-not (Test-Path (Join-Path $SourceDir "requirements.txt"))) { Fail "No requirements.txt in $SourceDir" }

# Copy code over the install folder. User data (settings.json, db/*.db, recordings, logs,
# models) is never part of the source, so it survives updates.
if ($SourceDir -ne $InstallDir) {
    $skipDirs  = @(".git", ".github", ".venv", "venv", "tests", "dist", "build", "packaging-desktop", "__pycache__", ".pytest_cache",
                   "recordings", "logs", "data", "models", "site", "cache", "python", "tools", "backups")
    $skipFiles = @("settings.json", "*.db", "*.db-shm", "*.db-wal", "*.log", "*.log.*", "*.pyc",
                   "dictations_brain_state.json", "Install Plainspoken.cmd", ".first-dictation-shown")
    $srcLen = $SourceDir.TrimEnd('\').Length
    Get-ChildItem -Path $SourceDir -Recurse -File -Force | ForEach-Object {
        $rel = $_.FullName.Substring($srcLen).TrimStart('\')
        $parts = $rel.Split('\')
        foreach ($p in $parts[0..($parts.Length - 2)]) { if ($skipDirs -contains $p) { return } }
        foreach ($pat in $skipFiles) { if ($_.Name -like $pat) { return } }
        $dest = Join-Path $InstallDir $rel
        $destDir = Split-Path $dest -Parent
        if (-not (Test-Path $destDir)) { New-Item -ItemType Directory -Force -Path $destDir | Out-Null }
        Copy-Item -LiteralPath $_.FullName -Destination $dest -Force
    }
}
Write-Ok "App files in $InstallDir"

# ---------------------------------------------------------------------------
# 4. uv
# ---------------------------------------------------------------------------
Write-Step "Getting uv (Python package manager by Astral)"
$uv = $null
$localUv = Join-Path $toolsDir "uv.exe"
if (Test-Path $localUv) { $uv = $localUv }
elseif ($cmd = Get-Command uv -ErrorAction SilentlyContinue) { $uv = $cmd.Source }
else {
    New-Item -ItemType Directory -Force -Path $toolsDir | Out-Null
    $env:UV_UNMANAGED_INSTALL = $toolsDir     # install only the binary, do not touch PATH
    try {
        $installer = Invoke-RestMethod -Uri "https://astral.sh/uv/install.ps1" -UseBasicParsing
        Invoke-Expression $installer | Out-Null
    } finally { Remove-Item Env:\UV_UNMANAGED_INSTALL -ErrorAction SilentlyContinue }
    if (-not (Test-Path $localUv)) { Fail "uv installation failed." }
    $uv = $localUv
}
Write-Ok "uv: $uv"

# ---------------------------------------------------------------------------
# 5. venv + packages
# ---------------------------------------------------------------------------
Write-Step "Creating the Python 3.12 environment"
if (Test-Path $venvPy) {
    $ver = & $venvPy -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
    if ($ver -ne "3.12") { Remove-Item -Recurse -Force $venvDir }
}
if (-not (Test-Path $venvPy)) {
    # uv prefers an installed Python 3.12 and downloads one only if none is found.
    Invoke-Native $uv @("venv", "--python", "3.12", "--seed", $venvDir)
}
Write-Ok "venv: $venvDir"

Write-Step "Installing packages (first time: a few minutes)"
Invoke-Native $uv @("pip", "install", "--python", $venvPy, "-r", (Join-Path $InstallDir "requirements.txt"))
if ($WithLocalWhisper) {
    Write-Step "Installing NVIDIA CUDA libraries for local GPU Whisper"
    Invoke-Native $uv @("pip", "install", "--python", $venvPy, "nvidia-cublas-cu12", "nvidia-cudnn-cu12==9.*")
}
Write-Ok "Packages installed"

# ---------------------------------------------------------------------------
# 6. settings.json
# ---------------------------------------------------------------------------
$settings = Join-Path $InstallDir "settings.json"
$example  = Join-Path $InstallDir "settings.example.json"
if (-not (Test-Path $settings) -and (Test-Path $example)) {
    Copy-Item $example $settings
    if ($WithLocalWhisper) {
        $defaults = Get-Content -LiteralPath $settings -Raw -Encoding UTF8 | ConvertFrom-Json
        $defaults.whisper_device = "auto"
        [IO.File]::WriteAllText($settings, ($defaults | ConvertTo-Json -Depth 16))
    }
    Write-Ok "Created settings.json"
}

# ---------------------------------------------------------------------------
# 7. Shortcuts
# ---------------------------------------------------------------------------
function New-AppShortcut($path) {
    $shell = New-Object -ComObject WScript.Shell
    $s = $shell.CreateShortcut($path)
    $s.TargetPath = $venvPyw
    $s.Arguments = "run.py"
    $s.WorkingDirectory = $InstallDir
    $icon = Join-Path $InstallDir "icon.ico"
    if (Test-Path $icon) { $s.IconLocation = $icon }
    $s.Description = "Plainspoken voice dictation"
    $s.WindowStyle = 7
    $s.Save()
}
if (-not $NoShortcuts) {
    Write-Step "Creating shortcuts"
    $startMenu = Join-Path ([Environment]::GetFolderPath("Programs")) "Plainspoken.lnk"
    New-AppShortcut $startMenu
    Write-Ok "Start Menu: $startMenu"
    $startup = Join-Path ([Environment]::GetFolderPath("Startup")) "Plainspoken.lnk"
    if ($NoAutostart) {
        if (Test-Path $startup) { Remove-Item $startup -Force }
    } else {
        New-AppShortcut $startup
        Write-Ok "Starts with Windows: $startup"
    }
}

if ($tmpRoot) { Remove-Item -Recurse -Force $tmpRoot -ErrorAction SilentlyContinue }
# The package cache (~500 MB) is only useful for the next update; free the disk space.
Remove-Item -Recurse -Force $env:UV_CACHE_DIR -ErrorAction SilentlyContinue

# ---------------------------------------------------------------------------
# 8. Start
# ---------------------------------------------------------------------------
if (-not $NoStart) {
    Write-Step "Starting Plainspoken"
    Start-Process -FilePath $venvPyw -ArgumentList "run.py" -WorkingDirectory $InstallDir -WindowStyle Hidden
}

$mins = [Math]::Round(((Get-Date) - $started).TotalMinutes, 1)
Write-Host ""
Write-Host "Plainspoken is installed in $InstallDir ($mins min)." -ForegroundColor Green
Write-Host "Next:"
Write-Host "  1. Open http://localhost:5000 (or the Plainspoken window) and go to Settings."
Write-Host "  2. Check your microphone and language (default es). Local Whisper downloads about 150 MB."
Write-Host "     For local summaries, install Ollama separately and run ollama pull gemma3:4b."
Write-Host "  3. Hold Ctrl+Alt, speak, release."
Write-Host "Settings file: $settings"
Write-Host "Update: run this installer again. Uninstall: $(Join-Path $InstallDir 'uninstall.ps1')"
