$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$port = if ($env:PMEMORY_PORT) { [int]$env:PMEMORY_PORT } else { 8787 }
$stopped = @()

$pidFile = Join-Path $root 'dist\run\server.pid'
if (Test-Path -LiteralPath $pidFile) {
    $pidValue = Get-Content -LiteralPath $pidFile -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($pidValue -match '^\d+$') {
        $proc = Get-Process -Id ([int]$pidValue) -ErrorAction SilentlyContinue
        if ($proc -and $proc.ProcessName -match '^pmemory-go$') {
            Stop-Process -Id $proc.Id -Force
            $stopped += $proc.Id
        }
    }
    Remove-Item -LiteralPath $pidFile -ErrorAction SilentlyContinue
}

$lines = netstat -ano | Select-String -Pattern 'LISTENING\s+(\d+)\s*$' | Where-Object { $_ -match "[:.]$port\s" }
foreach ($line in $lines) {
    if ($line.Line -match 'LISTENING\s+(\d+)\s*$') {
        $owningPid = [int]$Matches[1]
        if ($owningPid -eq $PID -or $stopped -contains $owningPid) { continue }
        $proc = Get-Process -Id $owningPid -ErrorAction SilentlyContinue
        if ($proc -and $proc.ProcessName -match '^pmemory-go$') {
            Stop-Process -Id $owningPid -Force
            $stopped += $owningPid
        }
    }
}
if ($stopped.Count -eq 0) {
    Write-Output "not_running port=$port"
} else {
    Write-Output "stopped pid=$($stopped -join ',')"
}
