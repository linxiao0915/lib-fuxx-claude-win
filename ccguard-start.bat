@echo off
rem CCGuard Windows launcher: run network check, ask [y/N], then launch.
rem Usage: ccguard-start.bat [desktop] [strict]
rem   desktop : launch Claude Desktop instead of Claude CLI
rem   strict  : only launch when every check passes (exit code 0)
chcp 65001 >nul
setlocal
set "PYTHONIOENCODING=utf-8"
set "KIND=cli"
if /i "%~1"=="desktop" set "KIND=desktop"
if /i "%~2"=="desktop" set "KIND=desktop"
if /i "%~1"=="strict" set "CCGUARD_STRICT=1"
if /i "%~2"=="strict" set "CCGUARD_STRICT=1"
where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python 3.9 or newer not found in PATH.
  exit /b 1
)
python -B "%~dp0ccguard.py" %KIND%
exit /b %errorlevel%
