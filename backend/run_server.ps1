param(
  [int]$Port = 8000,
  [string]$HostName = "127.0.0.1",
  [switch]$Reload,
  [string]$PythonPath
)

$ErrorActionPreference = 'Stop'

$repoRoot = Split-Path -Parent $PSScriptRoot
$appDir = $PSScriptRoot

$python = $PythonPath
if ([string]::IsNullOrWhiteSpace($python)) {
  $python = $env:PYTHON
}
if ([string]::IsNullOrWhiteSpace($python)) {
  $python = "python"
}

$uvicornArgs = @(
  "-m", "uvicorn",
  "app.main:app",
  "--app-dir", $appDir,
  "--host", $HostName,
  "--port", $Port
)

if ($Reload) {
  $uvicornArgs += "--reload"
}

Write-Host "Starting backend on http://${HostName}:${Port} (app-dir: $appDir)" -ForegroundColor Cyan
Write-Host "Run it like this:" -ForegroundColor DarkGray
Write-Host "  From repo root: .\backend\run_server.ps1 -Port $Port -HostName $HostName" -ForegroundColor DarkGray
Write-Host "  From backend folder: .\run_server.ps1 -Port $Port -HostName $HostName" -ForegroundColor DarkGray
Write-Host "If python isn't found, set env var PYTHON or pass -PythonPath (example: -PythonPath 'C:\\Users\\Admin\\.conda\\envs\\sp-research\\python.exe')." -ForegroundColor DarkGray

# Check if port is already in use (Windows)
try {
  $listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
} catch {
  $listener = $null
}

if ($listener) {
  $ownPid = $listener.OwningProcess
  $proc = $null
  try { $proc = Get-Process -Id $ownPid -ErrorAction SilentlyContinue } catch { }
  if ($proc) {
    Write-Host "Port $Port is already in use by process $($proc.ProcessName) (PID $ownPid). Stop that process or choose a different port." -ForegroundColor Yellow
  } else {
    Write-Host "Port $Port is already in use (PID $ownPid). Stop the process or choose a different port." -ForegroundColor Yellow
  }
  exit 1
}

& $python @uvicornArgs
