param(
    [Parameter(Mandatory = $true)][string]$File,
    [string]$ConfirmPhrase = 'RESTORE OVERWRITE'
)
$ErrorActionPreference = 'Stop'
$resolved = [System.IO.Path]::GetFullPath($File, (Get-Location).Path)
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$port = if ($env:PMEMORY_PORT) { [int]$env:PMEMORY_PORT } else { 8787 }
$listening = netstat -ano | Select-String -Pattern 'LISTENING\s+(\d+)\s*$' | Where-Object { $_ -match "[:.]$port\s" }
if ($listening) {
    throw "P-Memory is listening on port $port. Run scripts\stop-server.ps1 first, or use the HTTP endpoint POST /api/backup/restore."
}
python -m pmemory.cli backup restore --file $resolved --confirm-phrase $ConfirmPhrase
