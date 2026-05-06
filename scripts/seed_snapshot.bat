@echo off
setlocal

REM Wrapper for scripts\seed_snapshot.ps1
REM Usage:
REM   scripts\seed_snapshot.bat capture
REM   scripts\seed_snapshot.bat apply
REM   scripts\seed_snapshot.bat apply --purge

set ACTION=%1
if "%ACTION%"=="" set ACTION=capture

set PURGE=
if /I "%2"=="--purge" set PURGE=-Purge

powershell -ExecutionPolicy Bypass -File "%~dp0seed_snapshot.ps1" -Action %ACTION% %PURGE%
endlocal
