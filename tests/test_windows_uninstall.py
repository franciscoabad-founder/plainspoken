"""Exercise the Windows scripts against a disposable, offline installation."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows installer")
ROOT = Path(__file__).resolve().parents[1]


def run_script(folder, script, running=False):
    # No real processes, scheduled tasks or shortcuts in the test.
    command = r"""
    $ErrorActionPreference = 'Stop'
    function Get-CimInstance {
        if ($env:SIMULATE_RUNNING -eq '1') {
            [pscustomobject]@{ExecutablePath = Join-Path $env:TEST_INSTALL '.venv\Scripts\pythonw.exe'}
        }
    }
    function Get-ScheduledTask { return $null }
    function Test-Path {
        param($Path, $LiteralPath)
        if ($Path -like '*.lnk') { return $false }
        if ($LiteralPath) { return [IO.File]::Exists($LiteralPath) -or [IO.Directory]::Exists($LiteralPath) }
        return [IO.Directory]::Exists($Path)
    }
    & $env:TEST_SCRIPT -InstallDir $env:TEST_INSTALL
    """
    return subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
        env=dict(os.environ, TEST_INSTALL=str(folder), TEST_SCRIPT=str(ROOT / script),
                 SIMULATE_RUNNING=str(int(running))),
        capture_output=True, text=True, timeout=30,
    )


@pytest.fixture
def installation(tmp_path):
    for name in ("run.py", ".venv/pyvenv.cfg", "settings.example.json", "settings.json",
                 "data/interviews/test/notes.md", "db/flow.db", "recordings/test.wav"):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text("sample")
    return tmp_path


def test_keep_interviews_on_uninstall(installation):
    result = run_script(installation, "uninstall.ps1")
    assert result.returncode == 0, result.stderr
    assert not (installation / "run.py").exists()
    for name in ("data/interviews/test/notes.md", "settings.json", "db/flow.db", "recordings/test.wav"):
        assert (installation / name).read_text() == "sample"


@pytest.mark.parametrize("script", ["install.ps1", "uninstall.ps1"])
def test_do_not_interrupt_recordings(installation, script):
    result = run_script(installation, script, running=True)
    assert result.returncode != 0
    assert "Finish any recording" in result.stdout + result.stderr
    assert (installation / "run.py").read_text() == "sample"
