param(
    [Parameter(Mandatory = $true)][string]$File,
    [string]$ConfirmPhrase = 'RESTORE OVERWRITE'
)
$ErrorActionPreference = 'Stop'
if ([System.IO.Path]::IsPathRooted($File)) {
    $resolved = [System.IO.Path]::GetFullPath($File)
} else {
    $resolved = [System.IO.Path]::GetFullPath((Join-Path (Get-Location).Path $File))
}
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$port = if ($env:PMEMORY_PORT) { [int]$env:PMEMORY_PORT } else { 8787 }
$listening = netstat -ano | Select-String -Pattern 'LISTENING\s+(\d+)\s*$' | Where-Object { $_ -match "[:.]$port\s" }
if ($listening) {
    throw "P-Memory is listening on port $port. Run scripts\stop-server.ps1 first, or use the HTTP endpoint POST /api/backup/restore."
}
$exe = Join-Path $root 'dist\pmemory-go.exe'
& $exe backup restore --root $root --file $resolved --confirm-phrase $ConfirmPhrase --db (Join-Path $root 'dist\data\pmemory.sqlite3') --backup-dir (Join-Path $root 'dist\backups') --backup-key (Join-Path $root 'dist\.secrets\backup.key')
exit $LASTEXITCODE
