param(
  [ValidateSet('capture', 'apply')]
  [string]$Action = 'capture',

  [switch]$Purge
)

$ErrorActionPreference = 'Stop'

function Assert-DockerCompose {
  $cmd = Get-Command docker -ErrorAction SilentlyContinue
  if (-not $cmd) {
    throw 'Docker is not installed or not on PATH.'
  }
}

Assert-DockerCompose

if ($Action -eq 'capture') {
  Write-Host 'Capturing current DB -> backend/seed_data/final_seed_snapshot.json (inside container)...'
  docker compose exec -T backend python seed_snapshot.py export --out seed_data/final_seed_snapshot.json

  $containerId = (docker compose ps -q backend).Trim()
  if (-not $containerId) {
    throw 'Could not resolve backend container id (docker compose ps -q backend returned empty).'
  }

  $dest = Join-Path (Get-Location) 'backend\seed_data\final_seed_snapshot.json'
  Write-Host "Copying snapshot from container -> $dest"
  docker cp "$containerId`:/app/backend/seed_data/final_seed_snapshot.json" "$dest"

  Write-Host 'Done. Next: git add backend/seed_data/final_seed_snapshot.json'
  exit 0
}

if ($Action -eq 'apply') {
  if ($Purge) {
    Write-Host 'Applying snapshot with --purge (WIPES tables)...'
    docker compose exec backend python seed_snapshot.py apply --in seed_data/final_seed_snapshot.json --purge
  } else {
    Write-Host 'Applying snapshot without purge (fills missing rows only)...'
    docker compose exec backend python seed_snapshot.py apply --in seed_data/final_seed_snapshot.json
  }
  Write-Host 'Done.'
  exit 0
}

throw "Unknown action: $Action"
