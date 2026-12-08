@echo off
rem Deploy the CCGuard DNS self-heal guard: run at logon and every 5 minutes.
rem Restores DHCP DNS when it points at a TUN address that no longer exists,
rem so a closed or crashed FlClash never breaks name resolution.
rem Usage: selfheal-setup.bat   (must run as administrator)
chcp 65001 >nul
setlocal

net session >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Administrator rights required to register a scheduled task.
  echo         Right-click this file and choose "Run as administrator".
  exit /b 4
)

if not exist "%~dp0ccguard_dns_selfheal.ps1" (
  echo [ERROR] ccguard_dns_selfheal.ps1 not found next to this script.
  exit /b 1
)

powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%~dp0ccguard_dns_selfheal.ps1" -Install
exit /b %errorlevel%
