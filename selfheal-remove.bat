@echo off
rem Remove the CCGuard DNS self-heal guard task.
rem The script file itself is left in place; delete it manually if you want.
chcp 65001 >nul
setlocal

net session >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Administrator rights required to remove scheduled tasks.
  exit /b 4
)

if not exist "%~dp0ccguard_dns_selfheal.ps1" (
  echo [ERROR] ccguard_dns_selfheal.ps1 not found next to this script.
  exit /b 1
)

powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%~dp0ccguard_dns_selfheal.ps1" -Uninstall
exit /b %errorlevel%
