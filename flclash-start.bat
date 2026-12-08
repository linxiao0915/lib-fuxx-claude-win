@echo off
rem CCGuard FlClash launcher: start FlClash, point the physical NIC DNS at the
rem TUN kernel DNS, and restore the original DNS state when FlClash exits.
rem Usage: flclash-start.bat [-InterfaceAlias WLAN] [-FlClashExe <path>]
rem                           [-WaitSeconds 90] [-DryRun] [-Recover] [-KeepDns]
chcp 65001 >nul
setlocal

net session >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Administrator rights required to change NIC DNS settings.
  echo         Right-click this file and choose "Run as administrator",
  echo         or run it from an elevated PowerShell prompt.
  exit /b 4
)

if not exist "%~dp0flclash_dns_guard.ps1" (
  echo [ERROR] flclash_dns_guard.ps1 not found next to this script.
  exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0flclash_dns_guard.ps1" %*
exit /b %errorlevel%
