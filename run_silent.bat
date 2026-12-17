@echo off
REM Plainspoken - Silent launcher for Windows Task Scheduler
REM Uses pythonw.exe to suppress console window. Paths derive from this
REM script's own location (%~dp0) and the real system Python312 interpreter
REM (Plainspoken has no project venv) so it survives the repo moving/renaming - it
REM used to hardcode an absolute install path.
cd /d "%~dp0"
set "PYTHONW=%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
if not exist "%PYTHONW%" set "PYTHONW=pythonw.exe"
"%PYTHONW%" "%~dp0run.py"
