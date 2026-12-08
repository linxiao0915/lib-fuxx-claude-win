@echo off
rem CCGuard Windows installer: copies files and registers user PATH only.
chcp 65001 >nul
setlocal
set "PYTHONIOENCODING=utf-8"
where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python 3.9 or newer not found in PATH.
  echo Install Python from https://www.python.org/downloads/ and enable "Add python.exe to PATH".
  exit /b 1
)
python -B "%~dp0install_win.py" %*
exit /b %errorlevel%
