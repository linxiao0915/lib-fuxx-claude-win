@echo off
rem CCGuard guard switch: enable egress hardening in one step.
rem Points the physical NIC DNS at the TUN kernel DNS, disables IPv6 on those
rem NICs, and installs the self-heal task. Requires a connected TUN.
rem Usage: guard-on.bat [-InterfaceAlias WLAN]
chcp 65001 >nul
setlocal

net session >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Administrator rights required.
  echo         Right-click this file and choose "Run as administrator".
  exit /b 4
)

if not exist "%~dp0ccguard_guard.ps1" (
  echo [ERROR] ccguard_guard.ps1 not found next to this script.
  exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0ccguard_guard.ps1" -On %*
exit /b %errorlevel%
