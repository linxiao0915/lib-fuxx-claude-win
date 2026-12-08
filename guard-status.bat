@echo off
rem CCGuard guard switch: show current egress hardening state (read-only).
rem No administrator rights needed. Changes nothing.
rem Usage: guard-status.bat
chcp 65001 >nul
setlocal

if not exist "%~dp0ccguard_guard.ps1" (
  echo [ERROR] ccguard_guard.ps1 not found next to this script.
  exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0ccguard_guard.ps1" -Status
exit /b %errorlevel%
