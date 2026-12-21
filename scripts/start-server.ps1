$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
New-Item -ItemType Directory -Force -Path `
    (Join-Path $root 'dist\data'), `
    (Join-Path $root 'dist\backups'), `
    (Join-Path $root 'dist\.secrets'), `
    (Join-Path $root 'dist\logs'), `
    (Join-Path $root 'dist\run') | Out-Null

$port = if ($env:PMEMORY_PORT) { [int]$env:PMEMORY_PORT } else { 8787 }
$listenHost = if ($env:PMEMORY_HOST) { $env:PMEMORY_HOST } else { '127.0.0.1' }
$probeHost = if ($listenHost -in @('0.0.0.0', '::')) { '127.0.0.1' } else { $listenHost }

$existing = Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue
if ($existing) {
    Write-Output "already_listening port=$port pid=$($existing[0].OwningProcess)"
    exit 0
}

$exe = Join-Path $root 'dist\pmemory-go.exe'
if (-not (Test-Path -LiteralPath $exe)) {
    Write-Output "start_failed missing_binary=$exe"
    exit 1
}
$db = if ($env:PMEMORY_DB) { $env:PMEMORY_DB } else { Join-Path $root 'dist\data\pmemory.sqlite3' }
$dataDir = if ($env:PMEMORY_DATA_DIR) { $env:PMEMORY_DATA_DIR } else { Join-Path $root 'dist\data' }
$backupDir = if ($env:PMEMORY_BACKUP_DIR) { $env:PMEMORY_BACKUP_DIR } else { Join-Path $root 'dist\backups' }
$backupKey = if ($env:PMEMORY_BACKUP_KEY) { $env:PMEMORY_BACKUP_KEY } else { Join-Path $root 'dist\.secrets\backup.key' }
$issuedKeys = Join-Path $root 'dist\.secrets\issued-keys.json'
$credentialsKey = Join-Path $root 'dist\.secrets\credentials.key'
$keyFile = Join-Path $root 'dist\.secrets\client-keys.txt'

$outLog = Join-Path $root 'dist\logs\server.out.log'
$errLog = Join-Path $root 'dist\logs\server.err.log'
$arguments = @(
    '--addr', "${listenHost}:${port}",
    '--db', $db,
    '--writable-db',
    '--issued-keys', $issuedKeys,
    '--credentials-key', $credentialsKey,
    '--data-dir', $dataDir,
    '--backup-dir', $backupDir,
    '--backup-key', $backupKey
)
$process = Start-Process -FilePath $exe -ArgumentList $arguments `
    -WorkingDirectory $root -RedirectStandardOutput $outLog -RedirectStandardError $errLog `
    -WindowStyle Hidden -PassThru
Set-Content -LiteralPath (Join-Path $root 'dist\run\server.pid') -Value $process.Id -Encoding ascii

$healthUrl = "http://${probeHost}:${port}/healthz"
$ready = $false
for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Milliseconds 250
    if ($process.HasExited) { break }
    try {
        $response = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 2 -ErrorAction Stop
        if ($response.status -eq 'ok') { $ready = $true; break }
    } catch { }
}
if (-not $ready) {
    Write-Output "start_failed pid=$($process.Id) see logs\server.err.log"
    if (Test-Path $errLog) { Get-Content -LiteralPath $errLog -Tail 20 }
    exit 1
}

$baseUrl = "http://${probeHost}:${port}"
$globalSync = 'skipped'
$exitCode = 0
if ($env:PMEMORY_SKIP_GLOBAL_SYNC -ne '1') {
    $syncCode = 1
    $previousErrorAction = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $syncOutput = & $exe install-client --sync-known --provision-key --url $baseUrl --key-file $keyFile 2>&1
        $syncCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousErrorAction
    }
    $syncLog = Join-Path $root 'dist\logs\client-instructions-sync.log'
    $syncOutput | Set-Content -LiteralPath $syncLog -Encoding utf8
    if ($syncCode -eq 0) {
        $globalSync = 'ok'
    } else {
        $globalSync = "failed(code=$syncCode)"
        $exitCode = $syncCode
    }
}
Write-Output "started pid=$($process.Id) url=${baseUrl}/ global_sync=$globalSync"
if ($exitCode -ne 0) { exit $exitCode }
