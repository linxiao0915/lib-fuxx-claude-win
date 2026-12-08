@echo off
rem CCGuard guard switch: turn egress hardening off and restore the original state.
rem Restores NIC DNS, re-enables IPv6, and removes the self-heal task.
rem Safe to run even when no state backup exists.
rem Usage: guard-off.bat [-InterfaceAlias WLAN]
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

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0ccguard_guard.ps1" -Off %*
exit /b %errorlevel%
