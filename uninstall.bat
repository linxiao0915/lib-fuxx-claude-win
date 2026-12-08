@echo off
rem CCGuard Windows uninstaller.
chcp 65001 >nul
setlocal
set "PYTHONIOENCODING=utf-8"
where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python 3.9 or newer not found in PATH.
  exit /b 1
)
python -B "%~dp0install_win.py" --uninstall %*
exit /b %errorlevel%
