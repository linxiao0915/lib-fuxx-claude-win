@echo off
rem CCGuard Windows guard menu. With arguments, run the requested action directly.
setlocal DisableDelayedExpansion
chcp 65001 >nul

if not exist "%~dp0ccguard_guard.ps1" (
  echo [ERROR] ccguard_guard.ps1 not found next to this script.
  exit /b 1
)

set "CCGUARD_MENU_ARG="
if "%~1"=="" set "CCGUARD_MENU_ARG=-Menu"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0ccguard_guard.ps1" %CCGUARD_MENU_ARG% %*
exit /b %errorlevel%
