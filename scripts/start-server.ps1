$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$env:PYTHONDONTWRITEBYTECODE = '1'
New-Item -ItemType Directory -Force -Path (Join-Path $root 'logs'), (Join-Path $root 'run') | Out-Null

$port = if ($env:PMEMORY_PORT) { [int]$env:PMEMORY_PORT } else { 8787 }
$listenHost = if ($env:PMEMORY_HOST) { $env:PMEMORY_HOST } else { '127.0.0.1' }
$scheme = if ($env:PMEMORY_TLS_CERTFILE -and $env:PMEMORY_TLS_KEYFILE) { 'https' } else { 'http' }
$probeHost = if ($listenHost -in @('0.0.0.0', '::')) { '127.0.0.1' } else { $listenHost }

$existing = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue
if ($existing) {
    Write-Output "already_listening port=$port pid=$($existing[0].OwningProcess)"
    exit 0
}
$netstatLines = netstat -ano | Select-String -Pattern 'LISTENING\s+(\d+)\s*$' | Where-Object { $_ -match "[:.]$port\s" }
if ($netstatLines) {
    Write-Output "already_listening port=$port"
    exit 0
}

$python = if ($env:PMEMORY_PYTHON) { $env:PMEMORY_PYTHON } else { 'python' }
$outLog = Join-Path $root 'logs\server.out.log'
$errLog = Join-Path $root 'logs\server.err.log'
$stdinFile = Join-Path $root 'run\server.stdin'
if (-not (Test-Path -LiteralPath $stdinFile)) { New-Item -ItemType File -Path $stdinFile | Out-Null }
$process = Start-Process -FilePath $python -ArgumentList '-m', 'pmemory.server' `
    -WorkingDirectory $root -RedirectStandardInput $stdinFile `
    -RedirectStandardOutput $outLog -RedirectStandardError $errLog `
    -WindowStyle Hidden -PassThru
Set-Content -LiteralPath (Join-Path $root 'run\server.pid') -Value $process.Id -Encoding ascii

$healthUrl = "${scheme}://${probeHost}:${port}/healthz"
$ready = $false
for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Milliseconds 500
    if ($process.HasExited) { break }
    try {
        $request = @{ Uri = $healthUrl; TimeoutSec = 2; ErrorAction = 'Stop' }
        if ($scheme -eq 'https') { $request['SkipCertificateCheck'] = $true }
        $response = Invoke-RestMethod @request
        if ($response.status -eq 'ok') { $ready = $true; break }
    } catch { }
}
if (-not $ready) {
    Write-Output "start_failed pid=$($process.Id) see logs\server.err.log"
    if (Test-Path $errLog) { Get-Content -LiteralPath $errLog -Tail 20 }
    exit 1
}
$baseUrl = "${scheme}://${probeHost}:${port}"
$globalSync = 'skipped'
$exitCode = 0
if ($env:PMEMORY_SKIP_GLOBAL_SYNC -ne '1') {
    $installer = Join-Path $root 'scripts\install-client-instructions.py'
    if (Test-Path -LiteralPath $installer) {
        $previousErrorAction = $ErrorActionPreference
        $syncCode = 1
        try {
            $ErrorActionPreference = 'Continue'
            $syncOutput = & $python $installer --url $baseUrl --sync-known --provision-key 2>&1
            $syncCode = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $previousErrorAction
        }
        $syncLog = Join-Path $root 'logs\client-instructions-sync.log'
        $syncOutput | Set-Content -LiteralPath $syncLog -Encoding utf8
        if ($syncCode -eq 0) {
            $globalSync = 'ok'
        } else {
            $globalSync = "failed(code=$syncCode)"
            $exitCode = $syncCode
        }
    }
}
Write-Output "started pid=$($process.Id) url=${baseUrl}/ global_sync=$globalSync"
if ($exitCode -ne 0) { exit $exitCode }
