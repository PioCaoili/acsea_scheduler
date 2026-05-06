@echo off
setlocal

REM Starts the FastAPI backend reliably from any working directory.
REM Usage:
REM   backend\run_server.bat
REM   backend\run_server.bat 8000

set PORT=%1
if "%PORT%"=="" set PORT=8000

set APP_DIR=%~dp0

if not "%PYTHON%"=="" (
  set PY=%PYTHON%
) else (
  set PY=python
)

echo Starting backend on http://127.0.0.1:%PORT% (app-dir: %APP_DIR%)
echo If python isn't found, set PYTHON to your interpreter path.

%PY% -m uvicorn app.main:app --app-dir "%APP_DIR%" --host 127.0.0.1 --port %PORT%

endlocal
