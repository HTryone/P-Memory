# P-Memory server launcher: starts pmemory-go.exe detached and hidden, idempotent.
# Docs: docs/DEPLOYMENT.md

$ErrorActionPreference = 'Stop'
$dist = Join-Path (Split-Path -Parent $PSScriptRoot) 'dist'
$exe = Join-Path $dist 'pmemory-go.exe'
if (-not (Test-Path $exe)) { throw "binary not found: $exe" }

# Already healthy? Nothing to do.
try {
    $health = Invoke-RestMethod 'http://127.0.0.1:8787/healthz' -TimeoutSec 2
    Write-Output "SKIP: server already running ($($health.version))"
    exit 0
} catch {
    # Stale pid file from a dead process: clean it up before starting.
    $pidFile = Join-Path $dist 'run\server.pid'
    if (Test-Path $pidFile) {
        Stop-Process -Id ([int](Get-Content $pidFile -First 1).Trim()) -Force -ErrorAction SilentlyContinue
    }
}

Start-Process -FilePath $exe -ArgumentList 'service', 'start' -WorkingDirectory $dist -WindowStyle Hidden

$deadline = (Get-Date).AddSeconds(15)
while ((Get-Date) -lt $deadline) {
    try {
        $health = Invoke-RestMethod 'http://127.0.0.1:8787/healthz' -TimeoutSec 2
        Write-Output "OK: P-Memory $($health.version) listening on 127.0.0.1:8787"
        exit 0
    } catch { Start-Sleep -Milliseconds 500 }
}
Write-Error 'server did not become healthy within 15s'
exit 1
